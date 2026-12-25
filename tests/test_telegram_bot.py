import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch

from telegram.error import BadRequest

from telegram_bot import MAX_QUESTION, build_application


def make_update(text="منح ماجستير", chat_id=1):
    message = SimpleNamespace(text=text, chat_id=chat_id, reply_text=AsyncMock())
    return SimpleNamespace(effective_message=message)


class TelegramTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ask = AsyncMock(return_value=["<b>منحة ١</b>", "منحة ٢", "منحة ٣"])
        with patch("httpx.AsyncClient"):
            self.app = build_application("123:test", self.ask)
        self.commands, handler = self.app.handlers[0]
        self.search = handler.callback
        self.update = make_update()
        self.reply = self.update.effective_message.reply_text
        self.edit = self.reply.return_value.edit_text

    async def test_help_and_length_checks_do_not_use_apis(self):
        self.assertEqual(self.commands.commands, {"start", "help"})
        await self.commands.callback(self.update, None)
        self.reply.assert_awaited_once()
        for text in ("  ", "س" * (MAX_QUESTION + 1)):
            await self.search(make_update(text), None)
        self.ask.assert_not_awaited()

    async def test_progress_replaced_then_remaining_results_sent_in_order(self):
        await self.search(self.update, None)
        self.ask.assert_awaited_once_with("منح ماجستير")
        self.edit.assert_awaited_once_with("<b>منحة ١</b>")
        self.assertEqual(self.reply.await_args_list[1:], [call("منحة ٢"), call("منحة ٣")])
        self.assertTrue(self.app.bot.defaults.link_preview_options.is_disabled)
        self.assertEqual(self.app.bot.defaults.parse_mode, "HTML")

    async def test_deleted_progress_message(self):
        self.edit.side_effect = BadRequest("Message to edit not found")
        await self.search(self.update, None)
        self.assertEqual(self.reply.await_args_list[1], call("<b>منحة ١</b>"))

    async def test_errors_are_private_and_release_chat(self):
        self.ask.side_effect = [ValueError("private"), TimeoutError(), [], ["ok"]]
        with self.assertLogs("telegram_bot") as logs:
            await self.search(self.update, None)
        self.assertNotIn("private", str(logs.output))
        self.assertNotIn("private", self.edit.await_args.args[0])
        await self.search(self.update, None)
        self.assertIn("وقتًا طويلًا", self.edit.await_args.args[0])
        await self.search(self.update, None)
        self.assertIn("لم أجد", self.edit.await_args.args[0])
        await self.search(self.update, None)
        self.edit.assert_awaited_with("ok")

    async def test_only_same_chat_is_busy(self):
        started, finish = asyncio.Event(), asyncio.Event()

        async def ask(question):
            if question == "أول":
                started.set()
                await finish.wait()
            return ["ok"]

        self.ask.side_effect = ask
        async with asyncio.timeout(2):
            first = asyncio.create_task(self.search(make_update("أول"), None))
            await started.wait()
            await self.search(make_update("مكرر"), None)
            await self.search(make_update("جديد", chat_id=2), None)
            finish.set()
            await first
        self.assertEqual(self.ask.await_args_list, [call("أول"), call("جديد")])
