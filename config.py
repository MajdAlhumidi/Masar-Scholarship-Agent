"""Local configuration for the selected LLM provider and other services."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent

ENV_KEYS = frozenset({
    'OPENAI_API_KEY', 'OPENAI_MODEL',
    'LLM_PROVIDER', 'ZAI_API_KEY', 'ZAI_MODEL', 'ZAI_BASE_URL',
    'TAVILY_API_KEY', 'USE_MCP', 'PORT',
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


def get_llm_config():
    """Return ChatOpenAI arguments for exactly the selected provider."""
    provider = os.getenv("LLM_PROVIDER", "openai").strip().lower() or "openai"

    if provider == "zai":
        return {
            "model": os.getenv("ZAI_MODEL", "").strip(),
            "api_key": os.getenv("ZAI_API_KEY", "").strip(),
            "base_url": os.getenv("ZAI_BASE_URL", "").strip() or "https://api.z.ai/api/paas/v4",
        }

    if provider == "openai":
        return {
            "model": os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini",
            "api_key": os.getenv("OPENAI_API_KEY", "").strip(),
        }

    # Unknown provider or incomplete settings must not fall through to a
    # different provider or accidentally use its credentials.
    return {"model": "", "api_key": ""}


def llm_configured():
    settings = get_llm_config()
    return bool(settings["model"] and settings["api_key"])
