import asyncio
import os
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telegram import Update

from admin import COMMANDS, Owner, report
from config import load_settings
from database import Database, search_country
from telegram_bot import MAX_QUESTION, PRIVACY, build_application

OWNER = 5_000_000_123


class ActivityTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Database(Path(folder) / "bot.db")

    def test_configuration_allows_only_one_positive_numeric_user_id(self):
        keys = dict(TELEGRAM_BOT_TOKEN="test", ZAI_API_KEY="test", TAVILY_API_KEY="test")
        with patch.dict(os.environ, keys, clear=True), patch("config.load_dotenv"):
            self.assertIsNone(load_settings().admin_id)
            for value in ("0", "-99", "11,22", "@user", "+123456789", str(2**52)):
                os.environ["ADMIN_ID"] = value
                with self.assertRaises(SystemExit):
                    load_settings()
            os.environ["ADMIN_ID"] = str(OWNER)
            self.assertEqual(load_settings().admin_id, OWNER)

    def test_replay_restart_and_local_midnight(self):
        midnight = int(datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        self.db.record(1, "Ali", "ali", midnight - 1, 1, "أمس")
        self.db.record(2, "Joe", None, midnight, 2, "اليوم")
        self.db.record(2, "Joe", None, midnight, 2, "اليوم")
        self.db.record(3, "New", None, midnight, 3)
        self.db.record(3, "Old", "old", midnight - 10, 4)
        db = Database(self.db.path)
        self.assertEqual(db.counts(midnight), (3, 2, 2, 1))
        self.assertIn("New", report(db, "users"))
        self.assertNotIn("أمس", report(db, "today"))
        self.assertIn("أمس", report(db, "logs"))
        self.assertIn("إجمالي المستخدمين 3", report(db, "stats"))

    def test_local_country_counts_and_ambiguity(self):
        for i, query in enumerate(("المجر", "منح ماجستير في هنغاريا", "Hungary", "Russia",
                                   "منح في إيطاليا أو روسيا", "بدون بلد")):
            self.db.record(1, "Ali", None, 100, i, query)
        self.assertEqual(self.db.top(), [("HU", 3), ("RU", 1)])
        self.assertIn("هنغاريا — 3", report(self.db, "top"))
        self.assertEqual(search_country("ماجستير في New Zealand"), "NZ")
        self.assertEqual(search_country("ألمانيا وروسيا"), "")

    def test_pages_are_bounded_and_stable_for_equal_timestamps(self):
        for i in range(11):
            self.db.record(i + 1, "😃" * 80, "x" * 32, int(time.time()), i, f"بحث{i} " + "😃" * 790)
        for name in ("users", "logs", "today"):
            page = report(self.db, name)
            self.assertIn(f"/{name} 2", page)
            self.assertLessEqual(len(page.encode("utf-16-le")) // 2, 4096)
        self.assertIn("بحث10 ", report(self.db, "logs"))
        self.assertIn("بحث0 ", report(self.db, "logs", 3))
        self.assertNotIn("/users 3", report(self.db, "users", 2))


class AdminTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Database(Path(folder) / "bot.db")
        self.env = Path(folder) / ".env"
        self.env.write_text("ADMIN_ID=\nOTHER_KEY=example\n", encoding="utf-8")
        self.enterContext(patch("admin.ENV_FILE", self.env))
        self.ask = AsyncMock(return_value=["ok"])
        self.app = self.application(Owner(OWNER))
        self.serial = 0

    def application(self, owner):
        with patch("httpx.AsyncClient"):
            return build_application("123:test", self.ask, db=self.db, owner=owner)

    async def send(self, text, user=OWNER, *, chat=None, **fields):
        self.serial += 1
        bot = AsyncMock(username="TestBot", defaults=None)
        command = text.split()[0] if text.startswith("/") else None
        message = {
            "message_id": self.serial, "date": int(time.time()), "text": text,
            "from": {"id": user, "is_bot": False, "first_name": "Ali", "username": "testuser"},
            "chat": chat or {"type": "private", "id": user}, **fields,
        }
        if command:
            message["entities"] = [{"type": "bot_command", "offset": 0, "length": len(command)}]
        update = Update.de_json({"update_id": self.serial, "message": message}, bot)
        for handler in self.app.handlers[0]:
            check = handler.check_update(update)
            if check:
                context = SimpleNamespace(args=check[0] if isinstance(check, tuple) else [])
                await handler.callback(update, context)
                break
        return bot.send_message

    async def test_private_owner_only_and_no_api_usage(self):
        for command in COMMANDS:
            sent = await self.send(f"/{command}@TestBot")
            self.assertTrue(sent.await_args.kwargs["protect_content"])
            self.assertIsNone(sent.await_args.kwargs["parse_mode"])
            (await self.send(f"/{command}", 777)).assert_not_awaited()
            (await self.send(f"/{command}", chat={"type": "group", "id": -5})).assert_not_awaited()
        (await self.send("/logs@AnotherBot")).assert_not_awaited()
        (await self.send("/logs", chat={"type": "private", "id": 777})).assert_not_awaited()
        (await self.send("/logs", business_connection_id="business")).assert_not_awaited()
        origin = {"type": "hidden_user", "date": 123, "sender_user_name": "Someone"}
        (await self.send("/logs", forward_origin=origin)).assert_not_awaited()
        (await self.send("  /logs")).assert_not_awaited()
        self.ask.assert_not_awaited()
        self.assertEqual(self.db.counts(0), (0, 0, 0, 0))

    async def test_unconfigured_and_myid_never_grants_access(self):
        self.app = self.application(None)
        sent = await self.send("/myid", 777)
        self.assertIn("777", sent.await_args.kwargs["text"])
        (await self.send("/myid", chat={"type": "group", "id": -5})).assert_not_awaited()
        (await self.send("/start 777", 777)).assert_awaited_once()
        (await self.send("/users", 777)).assert_not_awaited()
        (await self.send("/users")).assert_not_awaited()
        self.ask.assert_not_awaited()

    async def test_pairing_requires_both_private_link_and_username_then_uses_only_id(self):
        owner = Owner(username="TestUser")
        self.app = self.application(owner)
        start = "/start " + owner.code
        stranger = {"id": 777, "is_bot": False, "first_name": "Ali", "username": "someone"}
        await self.send("https://t.me/TestBot?start=" + owner.code)
        await self.send("/start")
        await self.send("/start incorrect")
        await self.send(start, 777, **{"from": stranger})
        await self.send(start, chat={"type": "group", "id": -5})
        (await self.send("/stats")).assert_not_awaited()
        self.assertIsNone(owner.user_id)
        sent = await self.send(start)
        self.assertIn("تم ربط", sent.await_args.kwargs["text"])
        self.assertEqual(owner.user_id, OWNER)
        self.assertFalse(owner.code)
        self.assertEqual(self.env.read_text(encoding="utf-8"), f"ADMIN_ID={OWNER}\nOTHER_KEY=example\n")
        with patch("config.ENV_FILE", self.env), patch.dict(
            os.environ, dict(TELEGRAM_BOT_TOKEN="test", ZAI_API_KEY="test", TAVILY_API_KEY="test"),
            clear=True,
        ):
            self.assertEqual(load_settings().admin_id, OWNER)
        await self.send(start, 777)
        (await self.send("/users", 777)).assert_not_awaited()
        renamed = dict(stranger, id=OWNER)
        (await self.send("/users", **{"from": renamed})).assert_awaited_once()
        self.assertEqual(self.db.searches(10, 0), [])
        self.ask.assert_not_awaited()

    async def test_pairing_cannot_replace_existing_id_or_grant_on_save_error(self):
        self.assertFalse(Owner(OWNER, "testuser").code)
        owner = Owner(username="testuser")
        self.app = self.application(owner)
        with patch("admin.set_key", side_effect=PermissionError()):
            await self.send("/start " + owner.code)
        self.assertIsNone(owner.user_id)
        self.env.write_text("ADMIN_ID=123\n", encoding="utf-8")
        await self.send("/start " + owner.code)
        self.assertIsNone(owner.user_id)
        self.assertEqual(self.env.read_text(encoding="utf-8"), "ADMIN_ID=123\n")

    async def test_privacy_details_only_on_request(self):
        reply = await self.send("/privacy", 777)
        self.assertEqual(reply.await_args.kwargs["text"], PRIVACY)
        self.assertNotIn("محلي", PRIVACY)
        self.assertEqual(self.db.counts(0), (0, 0, 0, 0))
        self.ask.assert_not_awaited()

    async def test_help_search_and_owner_report(self):
        for command in ("/start", "/help"):
            text = (await self.send(command, 777)).await_args.kwargs["text"]
            self.assertIn("/privacy", text)
            self.assertNotIn("محلي", text)
            self.assertNotIn(PRIVACY, text)
            self.assertNotIn("/logs", text)
        self.assertIn("/logs", (await self.send("/help")).await_args.kwargs["text"])
        question = "منح في إيطاليا <b> & '"
        progress = await self.send(question, 777)
        self.assertEqual(progress.await_args.kwargs["text"], "أبحث عن المنح وأراجع شروط التقديم للسوريين…")
        await self.send("س" * (MAX_QUESTION + 1), 777)
        logs = (await self.send("/LOGS@TestBot 1")).await_args.kwargs["text"]
        for value in (question, "@testuser", "777"):
            self.assertIn(value, logs)
        self.assertIn("صفحة", (await self.send("/users -1")).await_args.kwargs["text"])
        self.assertEqual(self.db.counts(0), (2, 1, 2, 1))
        self.ask.assert_awaited_once_with(question)

    async def test_blocked_repeat_is_not_a_search_and_parallel_users_are_recorded(self):
        started, finish = asyncio.Event(), asyncio.Event()

        async def wait(question):
            started.set()
            await finish.wait()
            return ["ok"]

        self.ask.side_effect = wait
        async with asyncio.timeout(5):
            first = asyncio.create_task(self.send("روسيا"))
            await started.wait()
            await self.send("مكرر")
            finish.set()
            await asyncio.gather(first, *(self.send("روسيا", i) for i in range(1, 5)))
        self.assertEqual(self.db.counts(0), (5, 5, 5, 5))

    async def test_storage_failure_does_not_leak_user_data_or_break_search(self):
        with patch.object(self.db, "record", side_effect=sqlite3.OperationalError("secret")):
            with self.assertLogs("telegram_bot", "WARNING") as logs:
                await self.send("private")
        self.ask.assert_awaited_once_with("private")
        self.assertNotIn("secret", str(logs.output))
        self.assertNotIn("private", str(logs.output))
