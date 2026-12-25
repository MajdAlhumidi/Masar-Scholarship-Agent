import logging
import sqlite3
import sys

from telegram.error import InvalidToken, TelegramError

from admin import Owner
from agent import ScholarshipAgent
from config import load_settings
from database import Database
from telegram_bot import build_application


def main() -> None:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")
    # Telegram's startup traceback can include the complete rejected token.
    logging.getLogger("telegram").setLevel(logging.CRITICAL)
    settings = load_settings()
    agent = ScholarshipAgent(settings)
    owner = Owner(settings.admin_id, settings.admin_username)
    try:
        db = Database()
    except sqlite3.Error as exc:
        logging.warning("Activity storage unavailable: %s", type(exc).__name__)
        db = None

    async def ready(application):
        print(f"تم الاتصال بالبوت @{application.bot.username} بنجاح.", flush=True)
        if db is None:
            print("تعذّر فتح bot.db. البحث متاح والتسجيل والإدارة متوقفان.", flush=True)
        elif owner.code and sys.stdout.isatty():
            print("افتح رابط الإدارة لمرة واحدة من حسابك ثم اضغط Start. لا تشاركه مع أحد.", flush=True)
            print(f"https://t.me/{application.bot.username}?start={owner.code}", flush=True)
        elif owner.user_id is None:
            print("الإدارة مقفلة. أرسل /myid بالخاص، ثم ضع الرقم في ADMIN_ID داخل .env وأعد التشغيل.", flush=True)

    async def shutdown(_application):
        await agent.close()

    try:
        app = build_application(settings.telegram_token, agent.ask, db=db, owner=owner)
        app.post_init = ready
        app.post_shutdown = shutdown
        app.run_polling(allowed_updates=["message"], stop_signals=None)
    except InvalidToken:
        raise SystemExit("تحقّق من TELEGRAM_BOT_TOKEN في ملف .env.") from None
    except TelegramError as exc:
        raise SystemExit(f"تعذّر الاتصال بتلغرام ({type(exc).__name__}).") from None


if __name__ == "__main__":
    main()
