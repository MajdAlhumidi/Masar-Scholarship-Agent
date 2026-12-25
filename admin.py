"""Private Telegram reports. No calls to the scholarship agent."""

import asyncio
import logging
import secrets
import sqlite3
from datetime import datetime

from babel import Locale
from dotenv import dotenv_values, set_key
from telegram import Message, Update
from telegram.ext import Application, CommandHandler, ContextTypes, filters

from config import ENV_FILE
from database import Database

COMMANDS = ("stats", "users", "logs", "today", "top")
logger = logging.getLogger(__name__)


def direct_user(message: Message) -> bool:
    return bool(
        message and message.chat.type == "private" and message.from_user
        and not message.from_user.is_bot and message.chat_id == message.from_user.id
        and not (message.sender_chat or message.forward_origin or message.via_bot
                 or message.business_connection_id or message.sender_business_bot)
    )


class Owner:
    """A local one-time link can bind a configured username to a permanent user ID."""

    def __init__(self, user_id: int | None = None, username: str = ""):
        self.user_id = user_id
        self.username = username.casefold()
        self.code = secrets.token_urlsafe(24) if username and not user_id else ""

    def allows(self, message: Message) -> bool:
        return bool(self.user_id and direct_user(message) and message.from_user.id == self.user_id)

    def bind(self, message: Message, args: list[str]) -> bool:
        if not self.code or args != [self.code] or not direct_user(message):
            return False
        if (message.from_user.username or "").casefold() != self.username:
            return False
        # No await between verifying the single-use link and consuming it.
        if dotenv_values(ENV_FILE, interpolate=False).get("ADMIN_ID"):
            return False
        set_key(ENV_FILE, "ADMIN_ID", str(message.from_user.id), quote_mode="never")
        self.user_id = message.from_user.id
        self.code = ""
        return True


def _line(value: str, limit: int) -> str:
    text = " ".join(value.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def report(db: Database, command: str, page: int = 1) -> str:
    now = datetime.now()
    midnight = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    if command == "top":
        countries = Locale.parse("ar").territories
        rows = [f"{countries.get(code, code)} — {count}" for code, count in db.top()]
        return "🌍 أكثر الدول بحثًا\n\n" + ("\n".join(rows) or "لا توجد دول محددة بعد.")

    if command in ("stats", "today"):
        users, searches, active, recent = db.counts(midnight)
        today = f"نشاط اليوم {now:%Y-%m-%d}\nالمستخدمون اليوم {active}\nطلبات البحث اليوم {recent}"
        if command == "stats":
            return f"📊 إحصائيات البوت\nإجمالي المستخدمين {users}\nإجمالي طلبات البحث {searches}\n\n{today}"

    # Fetch one extra row to offer another page only when needed.
    size = 10 if command == "users" else 5
    offset = (page - 1) * size
    if command == "users":
        title = "👥 المستخدمون حسب آخر نشاط"
        rows = db.users(size + 1, offset)
    else:
        title = today if command == "today" else "🔎 آخر طلبات البحث"
        rows = db.searches(size + 1, offset, midnight if command == "today" else 0)
    parts = [f"{title} · صفحة {page}"]
    for user_id, name, username, timestamp, *question in rows[:size]:
        handle = f" @{username}" if username else ""
        when = datetime.fromtimestamp(timestamp)
        entry = f"👤 {_line(name, 48)}{handle} · {user_id}\n🕐 {when:%Y-%m-%d %H:%M}"
        if question:
            entry += f"\n🔍 {_line(question[0], 240)}"
        parts.append(entry)
    if not rows:
        parts.append("لا توجد سجلات في هذه الصفحة.")
    if len(rows) > size:
        parts.append(f"الصفحة التالية /{command} {page + 1}")
    return "\n\n".join(parts)


def register_admin(app: Application, db: Database, owner: Owner) -> None:
    async def handle(update: Update, context: ContextTypes.DEFAULT_TYPE):
        message = update.message
        if not direct_user(message):
            return
        command = message.text.split()[0][1:].split("@")[0].lower()
        if command == "myid":
            await message.reply_text(f"معرّف حسابك على تلغرام\n<code>{message.from_user.id}</code>")
            return
        if not owner.allows(message):
            return

        args = context.args
        if args and (command in ("stats", "top") or len(args) != 1
                     or not args[0].isdecimal() or len(args[0]) > 9 or int(args[0]) < 1):
            await message.reply_text(f"استخدم /{command}" if command in ("stats", "top")
                                     else f"أرسل رقم صفحة موجبًا مثل /{command} 2")
            return
        try:
            text = await asyncio.to_thread(report, db, command, int(args[0]) if args else 1)
        except sqlite3.Error as exc:
            logger.warning("Activity report failed: %s", type(exc).__name__)
            text = "تعذّر قراءة السجل الآن. حاول مجددًا بعد قليل."
        await message.reply_text(text, parse_mode=None, protect_content=True)

    app.add_handler(CommandHandler((*COMMANDS, "myid"), handle, filters=filters.UpdateType.MESSAGE))
