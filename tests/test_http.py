"""Exercise the real request parser/API handlers without needing network access."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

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
        cls.kb = KnowledgeBase(Path(cls.tmp.name) / 'integration.sqlite3')
        cls.prev_kb, cls.prev_agent = server.KB, server.AGENT
        server.KB, server.AGENT = cls.kb, ScholarshipAgent(cls.kb)
        cls.patch = patch.dict('os.environ', {'OPENAI_API_KEY': '', 'TAVILY_API_KEY': '', 'USE_MCP': '0'})
        cls.patch.start()

    @classmethod
    def tearDownClass(cls):
        cls.patch.stop()
        server.KB, server.AGENT = cls.prev_kb, cls.prev_agent
        cls.tmp.cleanup()

    def request(self, path, data=None, headers=None):
        body = b'' if data is None else json.dumps(data).encode('utf-8')
        method = 'GET' if data is None else 'POST'
        fields = {'Host': '127.0.0.1:8766', 'Content-Type': 'application/json', 'Content-Length': str(len(body)), **(headers or {})}
        raw = (f'{method} {path} HTTP/1.0\r\n' + ''.join(f'{k}: {v}\r\n' for k,v in fields.items()) + '\r\n').encode('ascii') + body
        conn = MemoryConnection(raw)
        server.Handler(conn, ('127.0.0.1', 0), SimpleNamespace())
        head, response_body = bytes(conn.output).split(b'\r\n\r\n',1)
        return int(head.split(b' ',2)[1]), response_body

    def test_static_assets(self):
        for path in ('/', '/styles.css', '/app.js'):
            status, body = self.request(path)
            self.assertEqual(status, 200)
            self.assertGreater(len(body), 100)

    def test_status(self):
        status, body = self.request('/api/status')
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual(payload['mode'], 'offline')
        self.assertIn('total', payload['stats'])

    def test_chat(self):
        status, body = self.request('/api/chat', {'country': 'italy', 'question': 'Italian scholarships official portals', 'history': []})
        self.assertEqual(status, 200, body)
        result = json.loads(body)
        self.assertTrue(result['answer'])
        self.assertEqual(result['mode'], 'offline')
        self.assertIsInstance(result['sources'], list)
        self.assertIsInstance(result['steps'], list)

    def test_consent_and_import(self):
        data = {'title': 'Integration sample', 'text': 'Student experience: read the university instructions about housing before applying.', 'country': 'italy', 'kind': 'community', 'format': 'text', 'consent': False}
        self.assertEqual(self.request('/api/import', data)[0], 400)
        data['consent'] = True
        status, body = self.request('/api/import', data)
        self.assertEqual(status, 200, body)
        self.assertGreater(json.loads(body)['count'], 0)

    def test_invalid_input(self):
        self.assertEqual(self.request('/api/chat', {'question': '', 'country': 'italy'})[0], 400)
        self.assertEqual(self.request('/api/chat', {'question': 'hello', 'country': 'invalid'})[0], 400)

    def test_cross_origin(self):
        self.assertEqual(self.request('/api/chat', {'question': 'hello'}, {'Origin': 'https://example.invalid'})[0], 403)


if __name__ == '__main__':
    unittest.main()
