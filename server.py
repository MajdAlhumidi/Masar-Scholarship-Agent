"""Local-first scholarship API; imports require an explicitly configured admin token."""
import hashlib
import hmac
import importlib.util
import json
import logging
import os
import re
import threading
import time
import uuid
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from config import ROOT, load_env, llm_configured
from knowledge import KnowledgeBase
from agent import ScholarshipAgent
from public_sources import load_packaged_snapshots

LOG = logging.getLogger('masar.http')
MAX_QUESTION = 3500
MAX_HISTORY_MESSAGES = 8
MAX_CHAT_BODY = 512 * 1024
MAX_IMPORT_BODY = 6 * 1024 * 1024
MAX_IMPORT_TEXT_BYTES = 3 * 1024 * 1024
MAX_IMPORT_TEXT_CHARS = 3_000_000
MAX_BODY_SECONDS = 20
SOCKET_IDLE_SECONDS = 10
COUNTRIES = {'italy', 'hungary', 'romania', 'uk', 'general'}
STATIC = {'/': ('index.html', 'text/html'), '/index.html': ('index.html', 'text/html'), '/styles.css': ('styles.css', 'text/css'), '/app.js': ('app.js', 'application/javascript')}
ADMIN_TOKEN_PATTERN = re.compile(r'[A-Za-z0-9_-]{32,256}\Z')


class RequestError(Exception):
    def __init__(self, status, message, headers=None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.headers = headers or {}


def _env_int(name, default, low, high):
    try:
        value = int(os.environ.get(name, str(default)))
        if low <= value <= high:
            return value
    except ValueError:
        pass
    LOG.warning('invalid_numeric_setting name=%s using_default=true', name)
    return default


def mode():
    return 'agent' if llm_configured() and importlib.util.find_spec('langchain_openai') and importlib.util.find_spec('langchain') else 'offline'


def country_value(value):
    if value is None or value == '' or value == 'all':
        return None
    if not isinstance(value, str) or value not in COUNTRIES:
        raise RequestError(400, 'البلد غير مدعوم.')
    return value


class Application:
    """Shared, injectable runtime state. Construct only at startup or in a test."""

    def __init__(self, kb, agent, *, admin_token='', chat_concurrency=4, chat_rate=60, clock=time.monotonic):
        self.kb = kb
        self.agent = agent
        self._admin_digest = None
        if isinstance(admin_token, str) and ADMIN_TOKEN_PATTERN.fullmatch(admin_token):
            self._admin_digest = hashlib.sha256(admin_token.encode('ascii')).digest()
        elif admin_token:
            LOG.warning('admin_import_disabled invalid_token_format=true')
        self._chat_slots = threading.BoundedSemaphore(chat_concurrency)
        self._import_slot = threading.BoundedSemaphore(1)
        self._chat_rate = chat_rate
        self._request_times = deque()
        self._rate_lock = threading.Lock()
        self._clock = clock

    @property
    def import_enabled(self):
        return self._admin_digest is not None

    def authorize_import(self, headers):
        if not self.import_enabled:
            raise RequestError(503, 'استيراد المصادر غير مفعّل؛ اطلب من المشرف تهيئة رمز الإدارة.')
        values = headers.get_all('Authorization', [])
        header = values[0] if len(values) == 1 else ''
        scheme, _, token = header.partition(' ')
        valid = scheme.lower() == 'bearer' and ADMIN_TOKEN_PATTERN.fullmatch(token)
        if not valid or not hmac.compare_digest(hashlib.sha256(token.encode('ascii')).digest(), self._admin_digest):
            raise RequestError(401, 'رمز الإدارة مطلوب أو غير صحيح.', {'WWW-Authenticate': 'Bearer realm="masar-admin"'})

    def chat(self, question, country, history):
        if not self._chat_slots.acquire(blocking=False):
            raise RequestError(503, 'خدمة البحث مشغولة الآن؛ جرّب بعد قليل.', {'Retry-After': '2'})
        try:
            with self._rate_lock:
                now = self._clock()
                while self._request_times and now - self._request_times[0] >= 60:
                    self._request_times.popleft()
                if len(self._request_times) >= self._chat_rate:
                    retry_after = max(1, int(60 - (now - self._request_times[0])) + 1)
                    raise RequestError(429, 'بلغت الخدمة حد الطلبات في الدقيقة؛ جرّب بعد قليل.', {'Retry-After': str(retry_after)})
                self._request_times.append(now)
            return self.agent.answer(question, country, history)
        finally:
            self._chat_slots.release()

    def import_source(self, value, title, country, kind, fmt, url):
        if not self._import_slot.acquire(blocking=False):
            raise RequestError(503, 'هناك عملية استيراد قيد التنفيذ؛ جرّب بعد قليل.', {'Retry-After': '2'})
        try:
            try:
                if fmt == 'telegram':
                    # Preserve KB's own size validation by supplying the original text.
                    count = self.kb.import_telegram(value, title, country, True, url)
                else:
                    count = self.kb.import_text(value, title, country, kind, True, url)
            except (ValueError, TypeError, UnicodeError) as exc:
                LOG.warning('import_invalid error_type=%s', type(exc).__name__)
                raise RequestError(400, 'تعذر استيراد المصدر؛ راجع صيغة الملف ومحتواه وحقوله.') from None
            return {'count': count, 'stats': self.kb.stats()}
        finally:
            self._import_slot.release()


def build_application(db_path=None):
    kb = KnowledgeBase(db_path)
    load_packaged_snapshots(kb)
    return Application(kb, ScholarshipAgent(kb),
                       admin_token=os.environ.get('MASAR_ADMIN_TOKEN', ''),
                       chat_concurrency=_env_int('MASAR_CHAT_CONCURRENCY', 4, 1, 16),
                       chat_rate=_env_int('MASAR_CHAT_REQUESTS_PER_MINUTE', 60, 1, 600))


class BoundedHTTPServer(ThreadingHTTPServer):
    """Bound total live request handlers without queuing additional work."""

    def __init__(self, address, app, workers=12):
        self.app = app
        self._workers = threading.BoundedSemaphore(workers)
        super().__init__(address, Handler)

    def get_request(self):
        conn, address = super().get_request()
        conn.settimeout(SOCKET_IDLE_SECONDS)
        return conn, address

    def process_request(self, request, client_address):
        if not self._workers.acquire(blocking=False):
            # Respond briefly, then close; never queue an unbounded worker pool.
            payload = b'{"error":"Service busy. Retry shortly."}'
            response = (b'HTTP/1.0 503 Service Unavailable\r\nContent-Type: application/json\r\n'
                        b'Cache-Control: no-store\r\nConnection: close\r\nRetry-After: 2\r\n'
                        + f'Content-Length: {len(payload)}\r\n\r\n'.encode('ascii') + payload)
            try:
                request.settimeout(.25)
                request.sendall(response)
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._workers.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._workers.release()

    def handle_error(self, request, client_address):
        # Keep arbitrary paths, headers, IPs, body content, and exception strings out of logs.
        LOG.warning('http_worker_failed')


class Handler(BaseHTTPRequestHandler):
    server_version = "MasarHTTP"
    sys_version = ""

    def setup(self):
        self.request_id = uuid.uuid4().hex
        self.started_at = time.monotonic()
        self.route = 'unknown'
        super().setup()

    def log_request(self, code='-', size='-'):
        LOG.info('http_request id=%s route=%s status=%s elapsed_ms=%.1f',
                 self.request_id, self.route, code, (time.monotonic() - self.started_at) * 1000)

    def log_message(self, format, *args):
        # The stdlib formatter includes arbitrary request lines and paths.
        pass

    def send_bytes(self, data, status=200, mime='application/json', headers=None):
        self.send_response(status)
        self.send_header('Content-Type', mime + '; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Request-ID', self.request_id)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        for key, value in (headers or {}).items():
            self.send_header(key, str(value))
        self.end_headers()
        self.wfile.write(data)

    def reply(self, payload, status=200, headers=None):
        self.send_bytes(json.dumps(payload, ensure_ascii=False).encode('utf-8'), status, headers=headers)

    def _validate_origin(self):
        # Explicit loopback Host allowlist; Origin is a browser safety check, never authentication.
        port = self.server.server_address[1]
        hosts = {f'127.0.0.1:{port}', f'localhost:{port}'}
        if port == 80:
            hosts.update({'127.0.0.1', 'localhost'})
        supplied_hosts = self.headers.get_all('Host', [])
        host = supplied_hosts[0].lower() if len(supplied_hosts) == 1 else ''
        if host not in hosts:
            raise RequestError(403, 'عنوان الخادم غير مسموح.')
        origins = self.headers.get_all('Origin', [])
        if origins and (len(origins) != 1 or origins[0] != 'http://' + host):
            raise RequestError(403, 'طلب من مصدر غير مسموح.')

    def _safe_path(self):
        try:
            return urlsplit(self.path).path
        except ValueError:
            raise RequestError(400, 'عنوان الطلب غير صالح.') from None

    def _run(self, operation):
        try:
            self._validate_origin()
            operation(self._safe_path())
        except RequestError as exc:
            try:
                self.reply({'error': exc.message}, exc.status, exc.headers)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                self.close_connection = True
        except (BrokenPipeError, ConnectionResetError):
            LOG.info('http_disconnected id=%s route=%s', self.request_id, self.route)
            self.close_connection = True
        except TimeoutError:
            self.close_connection = True
            try:
                self.reply({'error': 'انتهت مهلة استقبال الطلب.'}, 408)
            except OSError:
                pass
        except Exception as exc:
            LOG.error('http_failed id=%s route=%s error_type=%s', self.request_id, self.route, type(exc).__name__)
            try:
                self.reply({'error': 'تعذّر تنفيذ الطلب. راجع إعدادات الإيجنت أو جرّب مرة أخرى.'}, 500)
            except OSError:
                self.close_connection = True

    def do_GET(self):
        self._run(self._get)

    def _get(self, path):
        app = self.server.app
        if path == '/api/status':
            self.route = 'status'
            return self.reply({'mode': mode(), 'stats': app.kb.stats(),
                               'mcp_configured': os.environ.get('USE_MCP') == '1',
                               'mcp_enabled': os.environ.get('USE_MCP') == '1' and importlib.util.find_spec('mcp') is not None,
                               'web_enabled': bool(os.environ.get('TAVILY_API_KEY')),
                               'import_enabled': app.import_enabled})
        if path == '/favicon.ico':
            self.route = 'static'
            return self.send_bytes(b'', 204, 'image/x-icon')
        if path not in STATIC:
            raise RequestError(404, 'غير موجود')
        self.route = 'static'
        filename, mime = STATIC[path]
        target = ROOT / 'static' / filename
        if not target.is_file():
            raise RequestError(404, 'ملفات الواجهة غير متوفرة')
        self.send_bytes(target.read_bytes(), mime=mime)

    def _read_json(self, max_body):
        if self.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/json':
            raise RequestError(415, 'JSON مطلوب')
        try:
            lengths = self.headers.get_all('Content-Length', [])
            if len(lengths) != 1 or self.headers.get('Transfer-Encoding'):
                raise ValueError
            size = int(lengths[0])
        except (ValueError, TypeError):
            raise RequestError(400, 'حجم الطلب غير صالح.') from None
        if not 0 < size <= max_body:
            raise RequestError(413, 'حجم البيانات يتجاوز الحد المسموح.')
        buf = bytearray()
        deadline = time.monotonic() + MAX_BODY_SECONDS
        while len(buf) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RequestError(408, 'انتهت مهلة استقبال الطلب.')
            if hasattr(self.connection, 'settimeout'):
                self.connection.settimeout(min(remaining, SOCKET_IDLE_SECONDS))
            part = self.rfile.read1(min(65536, size - len(buf)))
            if not part:
                raise RequestError(400, 'الطلب غير مكتمل.')
            buf.extend(part)
        if hasattr(self.connection, 'settimeout'):
            self.connection.settimeout(SOCKET_IDLE_SECONDS)
        try:
            data = json.loads(buf.decode('utf-8'))
        except (ValueError, UnicodeError, RecursionError):
            raise RequestError(400, 'صيغة JSON غير صحيحة.') from None
        if not isinstance(data, dict):
            raise RequestError(400, 'صيغة البيانات غير صحيحة.')
        return data

    def do_POST(self):
        self._run(self._post)

    def _post(self, path):
        app = self.server.app
        if path == '/api/chat':
            self.route = 'chat'
            data = self._read_json(MAX_CHAT_BODY)
            country = country_value(data.get('country'))
            question = data.get('question')
            if not isinstance(question, str) or not question.strip() or len(question) > MAX_QUESTION:
                raise RequestError(400, 'اكتب سؤالاً من 1 إلى 3500 حرف.')
            try:
                question.encode('utf-8')
            except UnicodeError:
                raise RequestError(400, 'نص السؤال غير صالح.') from None
            history = data.get('history', [])
            if history is None:
                history = []
            if not isinstance(history, list):
                raise RequestError(400, 'صيغة سجل المحادثة غير صحيحة.')
            safe_history = []
            for item in history[-MAX_HISTORY_MESSAGES:]:
                if isinstance(item, dict) and item.get('role') in ('user', 'assistant') and isinstance(item.get('content'), str):
                    content = item['content'][:MAX_QUESTION]
                    try:
                        content.encode('utf-8')
                    except UnicodeError:
                        continue
                    safe_history.append({'role': item['role'], 'content': content})
            return self.reply(app.chat(question.strip(), country, safe_history))
        if path != '/api/import':
            raise RequestError(404, 'غير موجود')
        self.route = 'import'
        # Check authorization before reading/importing data or accessing the KB.
        app.authorize_import(self.headers)
        data = self._read_json(MAX_IMPORT_BODY)
        country = country_value(data.get('country'))
        title, value = data.get('title'), data.get('text')
        kind, fmt = data.get('kind', 'community'), data.get('format', 'text')
        url = data.get('source_url') or None
        if not isinstance(title, str) or not title.strip() or len(title) > 200:
            raise RequestError(400, 'عنوان المصدر مطلوب (حد 200 حرف).')
        if not isinstance(value, str) or not value.strip():
            raise RequestError(400, 'محتوى المصدر مطلوب.')
        try:
            title.encode('utf-8')
            too_large = len(value) > MAX_IMPORT_TEXT_CHARS or len(value.encode('utf-8')) > MAX_IMPORT_TEXT_BYTES
        except UnicodeError:
            raise RequestError(400, 'نص المصدر غير صالح.') from None
        if too_large:
            raise RequestError(413, 'الحد الأقصى لنص المصدر هو 3 ميغابايت و3 ملايين حرف.')
        if data.get('consent') is not True:
            raise RequestError(400, 'يجب أن تملك إذناً لاستخدام المصدر قبل استيراده.')
        if kind not in ('official', 'community') or fmt not in ('whatsapp', 'telegram', 'text'):
            raise RequestError(400, 'نوع المصدر أو الملف غير مدعوم.')
        if kind == 'official' and not url:
            raise RequestError(400, 'رابط المصدر الرسمي مطلوب.')
        if url:
            try:
                parsed = urlsplit(url) if isinstance(url, str) and len(url) <= 1000 else None
                if not parsed or parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username or parsed.password:
                    raise ValueError
            except (ValueError, TypeError, UnicodeError):
                raise RequestError(400, 'رابط المصدر غير صالح.') from None
        if fmt in ('whatsapp', 'telegram') and kind != 'community':
            raise RequestError(400, 'محادثات المجموعات تجارب مجتمعية وليست مصادر رسمية.')
        return self.reply(app.import_source(value, title.strip(), country or 'general', kind, fmt, url))


def main():
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s %(message)s')
    load_env()
    port = _env_int('PORT', 8766, 1, 65535)
    app = build_application()
    workers = _env_int('MASAR_HTTP_WORKERS', 12, 2, 64)
    server = BoundedHTTPServer(('127.0.0.1', port), app, workers)
    print(f'Scholarship Agent: http://127.0.0.1:{port}  [{mode()}]', flush=True)
    if not app.import_enabled:
        LOG.info('admin_import_disabled configure=MASAR_ADMIN_TOKEN')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
