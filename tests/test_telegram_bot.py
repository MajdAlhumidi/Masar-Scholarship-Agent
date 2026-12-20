"""Telegram adapter tests with a fake transport; no Telegram requests or secrets."""
import io
import json
import concurrent.futures
import threading
import unittest
import urllib.error
from unittest.mock import patch

from telegram_bot import TelegramAPI, TelegramBot, TelegramError, format_reply, split_reply


class FakeAPI:
    def __init__(self):
        self.messages = []

    def send_text(self, chat_id, text):
        self.messages.append((chat_id, text))


class FakeAgent:
    def __init__(self):
        self.calls = []

    def answer(self, question, country=None, history=None):
        self.calls.append((question, country, list(history)))
        return {"answer": "راجع المصدر الرسمي [S1].", "sources": [
            {"citation": "S1", "kind": "official", "verification": "official_snapshot", "url": "https://www.esteri.it/"}
        ]}


def update(update_id, chat_id, text=None, chat_type="private", bot=False):
    msg = {"chat": {"id": chat_id, "type": chat_type}, "from": {"id": chat_id, "is_bot": bot}}
    if text is not None:
        msg["text"] = text
    return {"update_id": update_id, "message": msg}


class BotTests(unittest.TestCase):
    def setUp(self):
        self.api = FakeAPI()
        self.agent = FakeAgent()
        self.now = 100.0
        self.bot = TelegramBot(self.api, self.agent, clock=lambda: self.now, max_chats=2, session_ttl=100, max_requests=4)

    def test_start_only_replies_to_active_private_chat(self):
        self.bot.handle_update(update(1, 9, "/start"))
        self.bot.handle_update(update(2, 999, "/start", chat_type="group"))
        self.bot.handle_update(update(3, 12, "/start", bot=True))
        self.bot.handle_update(update(4, 8, None))
        self.assertEqual(len(self.api.messages), 1)
        self.assertEqual(self.api.messages[0][0], 9)
        self.assertIn("Telegram", self.api.messages[0][1])
        self.assertIn("/reset", self.api.messages[0][1])
        self.assertEqual(self.agent.calls, [])

    def test_country_and_history_do_not_cross_chats(self):
        self.bot.handle_update(update(1, 11, "/country italy"))
        self.bot.handle_update(update(2, 11, "First question"))
        self.bot.handle_update(update(3, 22, "Other question"))
        self.bot.handle_update(update(4, 11, "Follow up"))
        self.assertEqual(self.agent.calls[0], ("First question", "italy", []))
        self.assertEqual(self.agent.calls[1], ("Other question", None, []))
        self.assertEqual(self.agent.calls[2][1], "italy")
        self.assertEqual(self.agent.calls[2][2][0]["content"], "First question")
        self.assertNotIn("Other question", str(self.agent.calls[2][2]))
        self.bot.handle_update(update(5, 11, "/reset"))
        self.now += 61
        self.bot.handle_update(update(6, 11, "New question"))
        self.assertEqual(self.agent.calls[-1], ("New question", None, []))

    def test_no_duplicate_update_responses(self):
        self.bot.handle_update(update(1, 5, "Q"))
        self.bot.handle_update(update(1, 5, "Q"))
        self.assertEqual(len(self.agent.calls), 1)

    def test_rate_limit_and_expiry(self):
        for i in range(1, 8):
            self.bot.handle_update(update(i, 1, "repeat"))
        self.assertEqual(len(self.agent.calls), 4)
        self.assertEqual(len(self.api.messages), 5)
        self.now += 101
        self.bot.handle_update(update(8, 1, "after expiry"))
        self.assertEqual(self.agent.calls[-1], ("after expiry", None, []))

    def test_session_count_bounded(self):
        for i in range(1, 6):
            self.bot.handle_update(update(i, i, "/start"))
        self.assertEqual(set(self.bot.sessions), {4, 5})

    def test_long_question_and_redact(self):
        self.bot.handle_update(update(1, 1, "A" * 3501))
        self.assertEqual(self.agent.calls, [])
        self.bot.handle_update(update(2, 1, "My email is example@example.com"))
        self.assertNotIn("example@example.com", str(self.agent.calls))
        self.assertNotIn("example@example.com", str(self.bot.sessions[1].history))

    def test_reply_split_utf16_bound(self):
        message = "🎓" * 12000
        pieces = list(split_reply(message))
        self.assertEqual("".join(pieces), message)
        for piece in pieces:
            self.assertLessEqual(len(piece.encode("utf-16-le")) // 2, 4096)

    def test_approved_citations_only(self):
        result = {"answer": "Official [S1] and private [S2] https://t.me/private/example", "sources": [
            {"citation": "S1", "kind": "official", "verification": "official_snapshot", "url": "https://www.esteri.it/"},
            {"citation": "S2", "kind": "community", "verification": "community_report", "url": "https://t.me/private/example"},
            {"citation": "S3", "kind": "official", "verification": "official_snapshot", "url": "https://chevening.org/"}
        ]}
        reply = format_reply(result)
        self.assertIn("https://www.esteri.it/", reply)
        self.assertNotIn("https://t.me/", reply)
        self.assertNotIn("https://chevening.org/", reply)

    def test_poll_offset_and_retry(self):
        calls = []
        delays = []
        queue = iter([TelegramError(429, 3), [update(2, 8, "second"), update(1, 9, "first")], TelegramError(409)])
        def fetch(offset):
            calls.append(offset)
            response = next(queue)
            if isinstance(response, Exception):
                raise response
            return response
        self.api.get_updates = fetch
        with patch("builtins.print"):
            self.assertEqual(self.bot.poll(sleeper=delays.append), 1)
        self.assertEqual(calls, [0, 0, 3])
        self.assertEqual(delays, [3])
        self.assertCountEqual([msg[0] for msg in self.api.messages], [9, 8])

    def test_independent_chats_concurrent_and_same_chat_fifo(self):
        entered = threading.Event()
        other_finished = threading.Event()
        observed = {}
        calls_lock = threading.Lock()

        class BlockingAgent(FakeAgent):
            def answer(self, question, country=None, history=None):
                if question == "first":
                    entered.set()
                    observed["first_saw_other"] = other_finished.wait(2)
                elif question == "other":
                    observed["other_saw_first"] = entered.wait(2)
                    other_finished.set()
                with calls_lock:
                    return super().answer(question, country, history)

        agent = BlockingAgent()
        bot = TelegramBot(self.api, agent, max_chats=2, max_workers=2)
        updates = [update(3, 1, "follow"), update(1, 1, "first"), update(2, 2, "other")]
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            offset = bot._process_batch(pool, updates, 0)
        self.assertEqual(offset, 4)
        self.assertTrue(observed["first_saw_other"])
        self.assertTrue(observed["other_saw_first"])
        follow = next(call for call in agent.calls if call[0] == "follow")
        self.assertEqual(follow[2][0]["content"], "first")
        self.assertNotIn("other", str(follow[2]))
        self.assertEqual(bot.metrics_snapshot()["attempted_updates"], 3)
        self.assertLessEqual(len(bot.sessions), 2)

    def test_batch_and_worker_limits(self):
        bot = TelegramBot(self.api, self.agent, max_workers=3, global_requests=100)
        updates = [update(i, i, "question") for i in range(1, 26)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            offset = bot._process_batch(pool, updates, 0)
            self.assertEqual(offset, 21)
            self.assertEqual(len(self.agent.calls), 20)
            offset = bot._process_batch(pool, updates, offset)
        self.assertEqual(offset, 26)
        self.assertEqual(len(self.agent.calls), 25)
        self.assertEqual(bot.metrics_snapshot()["batch_high_water"], 20)
        self.assertEqual(bot.metrics_snapshot()["workers"], 3)

    def test_reset_clears_session_at_rate_limit_without_resetting_quota(self):
        self.bot.handle_update(update(1, 1, "/country italy"))
        for i in range(2, 5):
            self.bot.handle_update(update(i, 1, "old context"))
        self.bot.handle_update(update(5, 1, "/reset"))
        self.assertIsNone(self.bot.sessions[1].country)
        self.assertEqual(self.bot.sessions[1].history, [])
        self.bot.handle_update(update(6, 1, "still limited"))
        self.assertEqual(len(self.agent.calls), 3)
        self.now += 61
        self.bot.handle_update(update(7, 1, "new"))
        self.assertEqual(self.agent.calls[-1], ("new", None, []))

    def test_global_budget_limits_independent_chats(self):
        bot = TelegramBot(self.api, self.agent, clock=lambda: self.now, global_requests=1)
        bot.handle_update(update(1, 1, "first"))
        bot.handle_update(update(2, 2, "second"))
        self.assertEqual(len(self.agent.calls), 1)
        self.assertEqual(bot.metrics_snapshot()["global_limited"], 1)
        self.now += 61
        bot.handle_update(update(3, 2, "second"))
        self.assertEqual(len(self.agent.calls), 2)

    def test_poll_expires_idle_sessions_without_new_message(self):
        self.bot.handle_update(update(1, 1, "old question"))
        self.now += 101
        queue = iter([[], TelegramError(409)])

        def fetch(offset):
            response = next(queue)
            if isinstance(response, Exception):
                raise response
            return response

        self.api.get_updates = fetch
        self.assertEqual(self.bot.poll(), 1)
        self.assertEqual(len(self.bot.sessions), 0)

    def test_rate_rejected_delivery_retries_once(self):
        delays = []
        attempts = []
        original_send = self.api.send_text

        def send(chat_id, text):
            attempts.append(chat_id)
            if len(attempts) == 1:
                raise TelegramError(429, 2)
            original_send(chat_id, text)

        self.api.send_text = send
        bot = TelegramBot(self.api, self.agent, send_sleeper=delays.append)
        bot.handle_update(update(1, 1, "question"))
        self.assertEqual(attempts, [1, 1])
        self.assertEqual(delays, [2])
        self.assertEqual(len(self.api.messages), 1)
        self.assertEqual(bot.metrics_snapshot()["delivery_retries"], 1)

    def test_ambiguous_delivery_does_not_retry_and_batch_continues(self):
        attempts = []
        original_send = self.api.send_text

        def send(chat_id, text):
            attempts.append(chat_id)
            if len(attempts) == 1:
                raise TelegramError()
            original_send(chat_id, text)

        self.api.send_text = send
        with self.assertLogs("telegram_bot", level="WARNING") as logs:
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                offset = self.bot._process_batch(pool, [update(1, 1, "private first"),
                                                        update(2, 1, "private second")], 0)
        self.assertEqual(offset, 3)
        self.assertEqual(attempts, [1, 1])
        self.assertEqual(len(self.api.messages), 1)
        self.assertEqual(self.agent.calls[1][2], [])
        self.assertEqual(self.bot.metrics_snapshot()["delivery_failed"], 1)
        self.assertNotIn("private first", "\n".join(logs.output))


class TransportTests(unittest.TestCase):
    TOKEN = "123456:ABCDEF_fake_token_value"

    def test_request_shape_and_plain_text(self):
        requests = []
        class Opener:
            def open(self, req, timeout):
                requests.append(req)
                return io.BytesIO(json.dumps({"ok": True, "result": {"is_bot": True, "username": "scholarships_bot"}}).encode())
        transport = TelegramAPI(self.TOKEN, opener=Opener())
        self.assertEqual(transport.get_me()["username"], "scholarships_bot")
        transport.send_text(123, "<hello>")
        self.assertEqual(requests[0].get_method(), "POST")
        self.assertTrue(requests[0].full_url.startswith("https://api.telegram.org/bot"))
        payload = json.loads(requests[1].data)
        self.assertEqual(payload["text"], "<hello>")
        self.assertNotIn("parse_mode", payload)
        self.assertTrue(payload["link_preview_options"]["is_disabled"])

    def test_errors_do_not_expose_token(self):
        class Opener:
            def open(self, req, timeout):
                body = json.dumps({"ok": False, "error_code": 401, "description": req.full_url}).encode()
                raise urllib.error.HTTPError(req.full_url, 401, req.full_url, {}, io.BytesIO(body))
        transport = TelegramAPI(self.TOKEN, opener=Opener())
        with self.assertRaises(TelegramError) as caught:
            transport.get_me()
        self.assertEqual(caught.exception.code, 401)
        self.assertNotIn(self.TOKEN, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
