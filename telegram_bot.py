import asyncio
import logging
import sqlite3
from collections.abc import Awaitable, Callable

from telegram import LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    Defaults,
    MessageHandler,
    filters,
)

from admin import COMMANDS, Owner, register_admin
from database import Database

MAX_QUESTION = 800
PRIVACY = (
    "يسجّل البوت اسمك واسم المستخدم ومعرّف حساب تلغرام وآخر نشاط ونصوص البحث وتوقيتها. "
    "يستطيع مدير البوت الاطّلاع على السجل. تُستخدم خدمات خارجية للبحث وتحليل الأسئلة، "
    "فتجنّب إرسال بيانات شخصية أو وثائق."
)
HELP = (
    "أبحث عن المنح وأوضح أهلية السوريين للتقديم مع روابط المصادر.\n\n"
    "أرسل اسم المنحة أو حدّد الدرجة والتخصص والبلد في رسالة واحدة.\n"
    "• هل تقبل المنحة التركية الطلاب السوريين؟\n"
    "• أبحث عن منح ماجستير ممولة في علوم الحاسوب في ألمانيا.\n\n"
    "اذكر بلد إقامتك إن كان مهمًا، وتجنّب إرسال بيانات شخصية أو وثائق."
)
logger = logging.getLogger(__name__)


async def log_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("Telegram error: %s", type(context.error).__name__)


async def privacy(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(PRIVACY)


def build_application(token: str, ask: Callable[[str], Awaitable[list[str]]], *,
                      db: Database | None = None, owner: Owner | None = None) -> Application:
    busy: set[int] = set()
    owner = owner or Owner()

    async def record(update: Update, question: str | None = None) -> None:
        if db is None:
            return
        user = update.effective_user
        message = update.effective_message
        if not user or user.is_bot or message.sender_chat:
            return
        try:
            await asyncio.to_thread(db.record, user.id, user.full_name, user.username,
                                    int(message.date.timestamp()), update.update_id, question)
        except sqlite3.Error as exc:
            logger.warning("Activity write failed: %s", type(exc).__name__)

    async def welcome(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        text = HELP
        if db is not None:
            text += "\n\nالخصوصية /privacy"
            if owner.code and message.text.lower().startswith("/start"):
                try:
                    if owner.bind(message, context.args):
                        text = "تم ربط الإدارة بحسابك. جرّب /stats الآن.\n\n" + text
                except OSError:
                    await message.reply_text("تعذّر حفظ المعرّف. استخدم /myid واضبط ADMIN_ID محليًا.")
                    return
            if owner.allows(message):
                text += "\n\nأوامر الإدارة\n" + " · ".join("/" + cmd for cmd in COMMANDS)
            await record(update)
        await message.reply_text(text)

    async def search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        question = message.text.strip()
        if question.startswith("/"):
            return
        if owner.code and owner.code in question:
            await message.reply_text("افتح رابط الربط مباشرة من جهازك وتجنّب إرساله في الرسائل.")
            return
        if not question or len(question) > MAX_QUESTION:
            await message.reply_text(f"أرسل سؤالًا عن المنح في حدود {MAX_QUESTION} حرف.")
            return
        if message.chat_id in busy:
            await message.reply_text("انتظر نتيجة البحث السابق ثم أرسل سؤالك.")
            return

        busy.add(message.chat_id)
        try:
            progress = await message.reply_text("أبحث عن المنح وأراجع شروط التقديم للسوريين…")
            await record(update, question)
            try:
                async with asyncio.timeout(120):
                    answers = await ask(question) or ["لم أجد نتائج موثّقة. جرّب اسم منحة محددة."]
            except TimeoutError:
                answers = ["استغرق البحث وقتًا طويلًا. جرّب تحديد اسم المنحة أو بلد الدراسة."]
            except Exception as error:
                logger.error("Search failed: %s", type(error).__name__)
                answers = ["تعذّر إتمام البحث الآن. حاول مجددًا بعد قليل."]

            try:
                await progress.edit_text(answers[0])
            except BadRequest:
                # The progress message may have been deleted.
                await message.reply_text(answers[0])
            for answer in answers[1:]:
                await message.reply_text(answer)
        finally:
            busy.discard(message.chat_id)

    defaults = Defaults(
        parse_mode=ParseMode.HTML, link_preview_options=LinkPreviewOptions(is_disabled=True)
    )
    app = Application.builder().token(token).defaults(defaults).concurrent_updates(4).build()
    app.add_handler(CommandHandler(["start", "help"], welcome, filters=filters.UpdateType.MESSAGE))
    if db is not None:
        app.add_handler(CommandHandler("privacy", privacy, filters=filters.UpdateType.MESSAGE))
        register_admin(app, db, owner)
    questions = filters.UpdateType.MESSAGE & filters.TEXT & ~filters.COMMAND
    app.add_handler(MessageHandler(questions, search))
    app.add_error_handler(log_error)
    return app
