"""Local, optional configuration; secrets never enter the web UI."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent

ENV_KEYS = frozenset({
    'OPENAI_API_KEY', 'OPENAI_MODEL', 'TAVILY_API_KEY', 'USE_MCP', 'PORT',
    'SCHOLARSHIP_EMBEDDINGS_PROVIDER', 'SCHOLARSHIP_EMBEDDINGS_MODEL',
    'SCHOLARSHIP_ALLOW_EXTERNAL_EMBEDDINGS', 'SCHOLARSHIP_EMBEDDINGS_MAX_NEW',
    'TELEGRAM_BOT_TOKEN', 'TELEGRAM_WORKERS', 'TELEGRAM_GLOBAL_REQUESTS_PER_MINUTE',
    'MASAR_ADMIN_TOKEN', 'MASAR_HTTP_WORKERS',
    'MASAR_CHAT_CONCURRENCY', 'MASAR_CHAT_REQUESTS_PER_MINUTE',
})


def load_env():
    path = ROOT / '.env'
    if path.exists():
        for line in path.read_text(encoding='utf-8-sig').splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                value = value[1:-1]
            if key in ENV_KEYS:
                os.environ.setdefault(key, value)
