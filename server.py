"""Local-first scholarship assistant HTTP API and static UI."""
import importlib.util
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from config import ROOT, load_env
from knowledge import KnowledgeBase
from agent import ScholarshipAgent
from public_sources import load_packaged_snapshots

load_env()
KB = KnowledgeBase()
load_packaged_snapshots(KB)
AGENT = ScholarshipAgent(KB)
MAX_BODY = 6 * 1024 * 1024
COUNTRIES = {'italy', 'hungary', 'romania', 'uk', 'general'}
STATIC = {'/': ('index.html', 'text/html'), '/index.html': ('index.html', 'text/html'), '/styles.css': ('styles.css', 'text/css'), '/app.js': ('app.js', 'application/javascript')}


def mode():
    return 'agent' if os.environ.get('OPENAI_API_KEY') and importlib.util.find_spec('langchain_openai') and importlib.util.find_spec('langchain') else 'offline'


def country_value(value):
    if value is None or value == '' or value == 'all':
        return None
    if not isinstance(value, str) or value not in COUNTRIES:
        raise ValueError('البلد غير مدعوم.')
    return value


class Handler(BaseHTTPRequestHandler):
    def send_bytes(self, data, status=200, mime='application/json'):
        self.send_response(status)
        self.send_header('Content-Type', mime + '; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(data)

    def reply(self, payload, status=200):
        self.send_bytes(json.dumps(payload, ensure_ascii=False).encode('utf-8'), status)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/api/status':
            return self.reply({'mode': mode(), 'stats': KB.stats(), 'mcp_configured': os.environ.get('USE_MCP') == '1', 'mcp_enabled': os.environ.get('USE_MCP') == '1' and importlib.util.find_spec('mcp') is not None, 'web_enabled': bool(os.environ.get('TAVILY_API_KEY'))})
        if path == '/favicon.ico':
            return self.send_bytes(b'', 204, 'image/x-icon')
        if path not in STATIC:
            return self.reply({'error': 'غير موجود'}, 404)
        filename, mime = STATIC[path]
        target = ROOT / 'static' / filename
        if not target.is_file():
            return self.reply({'error': 'ملفات الواجهة غير متوفرة'}, 404)
        self.send_bytes(target.read_bytes(), mime=mime)

    def do_POST(self):
        path = urlsplit(self.path).path
        if path not in {'/api/chat', '/api/import'}:
            return self.reply({'error': 'غير موجود'}, 404)
        # Refuse cross-site submissions to the local-only server.
        origin = self.headers.get('Origin')
        host = self.headers.get('Host', '')
        if origin and origin != 'http://' + host:
            return self.reply({'error': 'طلب من مصدر غير مسموح'}, 403)
        if self.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
            return self.reply({'error': 'JSON مطلوب'}, 415)
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= MAX_BODY:
                return self.reply({'error': 'حجم البيانات غير صالح (الحد 6 MB)'}, 413)
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError('صيغة البيانات غير صحيحة')
            country = country_value(data.get('country'))
            if path == '/api/chat':
                question = data.get('question')
                if not isinstance(question, str) or not question.strip() or len(question) > 3500:
                    raise ValueError('اكتب سؤالاً من 1 إلى 3500 حرف.')
                history = data.get('history') or []
                if not isinstance(history, list):
                    raise ValueError('صيغة سجل المحادثة غير صحيحة.')
                safe_history = []
                for item in history[-10:]:
                    if isinstance(item, dict) and item.get('role') in {'user', 'assistant'} and isinstance(item.get('content'), str):
                        safe_history.append({'role': item['role'], 'content': item['content'][:3500]})
                return self.reply(AGENT.answer(question.strip(), country, safe_history))
            title, value = data.get('title'), data.get('text')
            kind, fmt = data.get('kind', 'community'), data.get('format', 'text')
            url = data.get('source_url') or None
            if not isinstance(title, str) or not title.strip() or len(title) > 200:
                raise ValueError('عنوان المصدر مطلوب (حد 200 حرف).')
            if not isinstance(value, str) or not value.strip():
                raise ValueError('محتوى المصدر مطلوب.')
            if data.get('consent') is not True:
                raise ValueError('يجب أن تملك إذناً لاستخدام المصدر قبل استيراده.')
            if kind not in {'official', 'community'} or fmt not in {'whatsapp', 'telegram', 'text'}:
                raise ValueError('نوع المصدر أو الملف غير مدعوم.')
            if url and (not isinstance(url, str) or len(url) > 1000 or urlsplit(url).scheme not in {'http', 'https'} or not urlsplit(url).hostname):
                raise ValueError('رابط المصدر غير صالح.')
            if fmt in {'whatsapp', 'telegram'} and kind != 'community':
                raise ValueError('محادثات المجموعات تجارب مجتمعية وليست مصادر رسمية.')
            if fmt == 'telegram':
                payload = json.loads(value)
                count = KB.import_telegram(payload, title.strip(), country or 'general', True, url)
            else:
                count = KB.import_text(value, title.strip(), country or 'general', kind, True, url)
            return self.reply({'count': count, 'stats': KB.stats()})
        except (ValueError, TypeError, UnicodeError) as exc:
            return self.reply({'error': str(exc)[:300]}, 400)
        except Exception:
            return self.reply({'error': 'تعذّر تنفيذ الطلب. راجع إعدادات الإيجنت أو جرّب مرة أخرى.'}, 500)


def main():
    port = int(os.environ.get('PORT', '8766'))
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    print(f'Scholarship Agent: http://127.0.0.1:{port}  [{mode()}]', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
