"""Exercise the real request parser/API handlers without needing network access."""
import importlib.util
import io
import json
import secrets
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import server
from knowledge import KnowledgeBase
from agent import ScholarshipAgent


class MemoryConnection:
    def __init__(self, request):
        self.input = io.BytesIO(request)
        self.output = bytearray()

    def makefile(self, mode, buffering=-1):
        return self.input

    def sendall(self, data):
        self.output.extend(data)


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.patch = patch.dict('os.environ', {'LLM_PROVIDER': 'openai', 'OPENAI_MODEL': 'gpt-4o-mini', 'OPENAI_API_KEY': '', 'TAVILY_API_KEY': '', 'USE_MCP': '0', 'SCHOLARSHIP_EMBEDDINGS_PROVIDER': 'off'})
        cls.patch.start()
        cls.kb = KnowledgeBase(Path(cls.tmp.name) / 'integration.sqlite3')
        cls.token = secrets.token_urlsafe(32)
        cls.auth = {'Authorization': f'Bearer {cls.token}'}

    @classmethod
    def tearDownClass(cls):
        cls.patch.stop()
        cls.tmp.cleanup()

    def setUp(self):
        self.app = server.Application(self.kb, ScholarshipAgent(self.kb), admin_token=self.token)

    def request(self, path, data=None, headers=None, *, app=None, raw_body=None, response_headers=False):
        body = raw_body if raw_body is not None else b'' if data is None else json.dumps(data).encode('utf-8')
        method = 'GET' if data is None and raw_body is None else 'POST'
        fields = {'Host': '127.0.0.1:8766', 'Content-Type': 'application/json', 'Content-Length': str(len(body)), **(headers or {})}
        raw = (f'{method} {path} HTTP/1.0\r\n' + ''.join(f'{k}: {v}\r\n' for k,v in fields.items()) + '\r\n').encode('ascii') + body
        conn = MemoryConnection(raw)
        server.Handler(conn, ('127.0.0.1', 0), SimpleNamespace(app=app or self.app, server_address=('127.0.0.1', 8766)))
        head, response_body = bytes(conn.output).split(b'\r\n\r\n', 1)
        result = int(head.split(b' ', 2)[1]), response_body
        return (*result, head) if response_headers else result

    @staticmethod
    def sample_import(consent=True):
        return {'title': 'Integration sample', 'text': 'Student experience: read the university instructions about housing before applying.', 'country': 'italy', 'kind': 'community', 'format': 'text', 'consent': consent}

    def test_static_assets(self):
        for path in ('/', '/styles.css', '/app.js'):
            status, body = self.request(path)
            self.assertEqual(status, 200)
            self.assertGreater(len(body), 100)
            self.assertNotIn(self.token.encode('ascii'), body)

    def test_status(self):
        status, body = self.request('/api/status')
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload['mode'], 'offline')
        self.assertIn('total', payload['stats'])
        self.assertIs(payload['import_enabled'], True)
        self.assertNotIn(self.token.encode('ascii'), body)

    @patch.dict('os.environ', {'LLM_PROVIDER': 'zai', 'ZAI_MODEL': 'glm-5.3-flash', 'ZAI_API_KEY': 'synthetic-zai-key', 'OPENAI_API_KEY': ''})
    def test_status_reports_configured_zai_agent(self):
        with patch('server.importlib.util.find_spec', return_value=object()):
            status, body = self.request('/api/status')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['mode'], 'agent')
        self.assertNotIn(b'synthetic-zai-key', body)

    @patch.dict('os.environ', {'LLM_PROVIDER': 'zai', 'ZAI_MODEL': 'glm-5.3-flash', 'ZAI_API_KEY': '', 'OPENAI_API_KEY': 'synthetic-openai-key'})
    def test_status_stays_offline_when_selected_zai_key_is_missing(self):
        with patch('server.importlib.util.find_spec', return_value=object()):
            status, body = self.request('/api/status')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['mode'], 'offline')
        self.assertNotIn(b'synthetic-openai-key', body)

    def test_chat(self):
        status, body = self.request('/api/chat', {'country': 'italy', 'question': 'Italian scholarships official portals', 'history': []})
        self.assertEqual(status, 200, body)
        result = json.loads(body)
        self.assertTrue(result['answer'])
        self.assertEqual(result['mode'], 'offline')
        self.assertIsInstance(result['sources'], list)
        self.assertIsInstance(result['steps'], list)

    def test_import_requires_admin(self):
        original = self.kb.stats()['total']
        for headers in (None, {'Authorization': 'Bearer ' + secrets.token_urlsafe(32)}):
            status, body, head = self.request('/api/import', self.sample_import(), headers, response_headers=True)
            self.assertEqual(status, 401, body)
            self.assertIn(b'WWW-Authenticate: Bearer', head)
        self.assertEqual(self.kb.stats()['total'], original)

    def test_import_fails_closed_if_not_configured(self):
        for token in ('', 'short'):
            app = server.Application(self.kb, ScholarshipAgent(self.kb), admin_token=token)
            self.assertFalse(json.loads(self.request('/api/status', app=app)[1])['import_enabled'])
            self.assertEqual(self.request('/api/import', self.sample_import(), self.auth, app=app)[0], 503)

    def test_consent_and_import(self):
        data = self.sample_import(consent=False)
        self.assertEqual(self.request('/api/import', data, self.auth)[0], 400)
        data['consent'] = True
        status, body = self.request('/api/import', data, self.auth)
        self.assertEqual(status, 200, body)
        self.assertGreater(json.loads(body)['count'], 0)

    def test_telegram_import_passes_text_and_validates_limits(self):
        data = self.sample_import()
        data.update({'format': 'telegram', 'text': json.dumps({'messages': [{'id': 1, 'text': 'Student question', 'date': '2026-01-01'}]})})
        with patch.object(self.kb, 'import_telegram', return_value=1) as ingest:
            self.assertEqual(self.request('/api/import', data, self.auth)[0], 200)
            self.assertIsInstance(ingest.call_args.args[0], str)
            self.assertEqual(ingest.call_args.args[0], data['text'])
        data['text'] = 'x' * (server.MAX_IMPORT_TEXT_BYTES + 1)
        self.assertEqual(self.request('/api/import', data, self.auth)[0], 413)

    def test_invalid_input(self):
        self.assertEqual(self.request('/api/chat', {'question': '', 'country': 'italy'})[0], 400)
        self.assertEqual(self.request('/api/chat', {'question': 'hello', 'country': 'invalid'})[0], 400)
        self.assertEqual(self.request('/api/chat', {'question': 'hello', 'history': {}})[0], 400)
        self.assertEqual(self.request('/api/chat', {'question': 'x' * (server.MAX_QUESTION + 1)})[0], 400)
        data = self.sample_import()
        data['kind'] = 'official'
        self.assertEqual(self.request('/api/import', data, self.auth)[0], 400)
        data['source_url'] = 'https://example.invalid/'
        data['format'] = 'telegram'
        self.assertEqual(self.request('/api/import', data, self.auth)[0], 400)
        data['format'] = []
        self.assertEqual(self.request('/api/import', data, self.auth)[0], 400)

    def test_valid_max_question_no_silent_api_truncation(self):
        question = 'x' * (server.MAX_QUESTION - 1) + 'z'
        history = [{'role': 'user', 'content': str(i)} for i in range(15)]
        with patch.object(self.app.agent, 'answer', return_value={'answer': 'ok'}) as answer:
            self.assertEqual(self.request('/api/chat', {'question': question, 'history': history})[0], 200)
            self.assertEqual(answer.call_args.args[0], question)
            self.assertEqual(answer.call_args.args[2], history[-server.MAX_HISTORY_MESSAGES:])

    def test_body_size_malformed_and_content_type(self):
        self.assertEqual(self.request('/api/chat', {'question': 'hello'}, {'Content-Length': str(server.MAX_CHAT_BODY + 1)})[0], 413)
        self.assertEqual(self.request('/api/chat', {'question': 'hello'}, {'Content-Length': '1000000x'})[0], 400)
        self.assertEqual(self.request('/api/chat', {'question': 'hello'}, {'Content-Length': '10000'})[0], 400)
        self.assertEqual(self.request('/api/chat', {'question': 'hello'}, {'Content-Type': 'text/plain'})[0], 415)
        self.assertEqual(self.request('/api/chat', raw_body=b'{"question":')[0], 400)

    def test_cross_origin_and_host_checks(self):
        self.assertEqual(self.request('/api/chat', {'question': 'hello'}, {'Origin': 'https://example.invalid'})[0], 403)
        self.assertEqual(self.request('/api/status', headers={'Host': 'example.invalid'})[0], 403)
        self.assertEqual(self.request('/api/chat', {'question': 'hello'}, {'Origin': 'http://127.0.0.1:8766'})[0], 200)
        self.assertEqual(self.request('/api/import', self.sample_import(), {**self.auth, 'Origin': 'https://example.invalid'})[0], 403)

    def test_rate_limit_and_recovery(self):
        now = [100.0]
        app = server.Application(self.kb, Mock(answer=Mock(return_value={'answer':'ok'})), chat_rate=1, clock=lambda: now[0])
        self.assertEqual(self.request('/api/chat', {'question':'hello'}, app=app)[0], 200)
        status, _, headers = self.request('/api/chat', {'question':'again'}, app=app, response_headers=True)
        self.assertEqual(status, 429)
        self.assertIn(b'Retry-After:', headers)
        now[0] += 61
        self.assertEqual(self.request('/api/chat', {'question':'later'}, app=app)[0], 200)
        self.assertEqual(app.agent.answer.call_count, 2)

    def test_chat_admission_and_slot_release(self):
        started = threading.Event()
        finish = threading.Event()

        def blocking_answer(*args):
            started.set()
            finish.wait(timeout=5)
            return {'answer': 'ok'}

        app = server.Application(self.kb, Mock(answer=Mock(side_effect=blocking_answer)), chat_concurrency=1)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.request, '/api/chat', {'question':'first'}, app=app)
            try:
                self.assertTrue(started.wait(timeout=2))
                status, _, headers = self.request('/api/chat', {'question':'second'}, app=app, response_headers=True)
                self.assertEqual(status, 503)
                self.assertIn(b'Retry-After:', headers)
                self.assertEqual(app.agent.answer.call_count, 1)
            finally:
                finish.set()
            self.assertEqual(first.result(timeout=2)[0], 200)
        self.assertEqual(self.request('/api/chat', {'question':'third'}, app=app)[0], 200)

    def test_worker_admission_limit(self):
        listener = object.__new__(server.BoundedHTTPServer)
        listener._workers = threading.BoundedSemaphore(1)
        self.assertTrue(listener._workers.acquire(blocking=False))
        listener.shutdown_request = Mock()
        connection = Mock()
        listener.process_request(connection, ('127.0.0.1', 1))
        self.assertIn(b'503 Service Unavailable', connection.sendall.call_args.args[0])
        listener.shutdown_request.assert_called_once_with(connection)
        listener._workers.release()

    def test_error_is_sanitized_and_slot_released(self):
        marker = 'PRIVATE_TEST_MARKER'
        app = server.Application(self.kb, Mock(answer=Mock(side_effect=RuntimeError(marker))), chat_concurrency=1)
        with self.assertLogs('masar.http', level='ERROR') as logs:
            status, body = self.request('/api/chat', {'question':marker}, app=app)
        self.assertEqual(status, 500)
        self.assertNotIn(marker.encode('utf-8'), body)
        self.assertNotIn(marker, ''.join(logs.output))
        app.agent.answer.side_effect = None
        app.agent.answer.return_value = {'answer':'ok'}
        self.assertEqual(self.request('/api/chat', {'question':'later'}, app=app)[0], 200)

    def test_module_import_does_not_initialize_database(self):
        spec = importlib.util.spec_from_file_location('_test_server_import', server.__file__)
        isolated = importlib.util.module_from_spec(spec)
        with patch('knowledge.KnowledgeBase', side_effect=AssertionError('unexpected database initialization')) as kb, patch('public_sources.load_packaged_snapshots') as seed:
            spec.loader.exec_module(isolated)
            kb.assert_not_called()
            seed.assert_not_called()


if __name__ == '__main__':
    unittest.main()
