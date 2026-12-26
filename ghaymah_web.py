"""Optional HTTP entry point for Ghaymah. Local polling stays in main.py."""

import hmac
import logging
import os
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web
from telegram import Update
from telegram.error import TelegramError

from admin import Owner
from agent import ScholarshipAgent
from config import load_settings
from database import Database
from telegram_bot import build_application

REQUIRED = ("PUBLIC_URL", "TELEGRAM_BOT_TOKEN", "ZAI_API_KEY", "TAVILY_API_KEY", "ADMIN_ID")


def create_server():
    server = web.Application(client_max_size=1024 * 1024)
    app = None
    secret = ""

    async def lifecycle(_):
        nonlocal app, secret
        missing = [key for key in REQUIRED if not os.getenv(key, "").strip()]
        if missing:
            # The first deployment obtains a public URL before enabling Telegram.
            logging.warning("Setup required. Missing %s", ", ".join(missing))
            yield
            return

        url = os.environ["PUBLIC_URL"].strip().rstrip("/")
        parts = urlsplit(url)
        if (parts.scheme != "https" or not parts.hostname or parts.username is not None
                or parts.path or parts.query or parts.fragment or parts.port not in (None, 443)):
            raise SystemExit("PUBLIC_URL must be the HTTPS origin of this app.")

        settings = load_settings()
        # A stable secret keeps the same webhook valid when the container wakes up.
        secret = hmac.new(settings.telegram_token.encode(), b"ghaymah-v1", "sha256").hexdigest()
        db = Database(Path(os.getenv("BOT_DB_PATH", "/data/bot.db")))
        agent = ScholarshipAgent(settings)
        try:
            bot_app = build_application(settings.telegram_token, agent.ask, db=db,
                                        owner=Owner(settings.admin_id))
            async with bot_app:
                await bot_app.bot.set_webhook(
                    url=url + "/telegram", secret_token=secret, max_connections=2,
                    allowed_updates=["message"], drop_pending_updates=False,
                )
                await bot_app.start()
                app = bot_app
                print("Telegram webhook ready.", flush=True)
                try:
                    yield
                finally:
                    # Keep Telegram's webhook when the container sleeps.
                    app = None
                    await bot_app.stop()
        finally:
            await agent.close()

    async def health(_):
        return web.Response(text="ready" if app is not None else "setup")

    async def receive(request):
        if app is None:
            raise web.HTTPServiceUnavailable()
        header = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not hmac.compare_digest(header.encode(), secret.encode()):
            raise web.HTTPForbidden()
        try:
            data = await request.json()
            if not isinstance(data, dict) or type(data.get("update_id")) is not int:
                raise web.HTTPBadRequest()
            update = Update.de_json(data, app.bot)
        except (ValueError, KeyError, TypeError, AttributeError):
            raise web.HTTPBadRequest() from None
        # Acknowledge immediately. The existing handlers run searches in the background.
        await app.update_queue.put(update)
        return web.Response(text="ok")

    server.cleanup_ctx.append(lifecycle)
    server.router.add_get("/", health)
    server.router.add_post("/telegram", receive)
    return server


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    logging.getLogger("telegram").setLevel(logging.CRITICAL)
    try:
        web.run_app(create_server(), host="0.0.0.0", port=int(os.getenv("PORT", "8080")),
                    access_log=None, print=None)
    except TelegramError as exc:
        raise SystemExit(f"Telegram setup failed ({type(exc).__name__}).") from None
