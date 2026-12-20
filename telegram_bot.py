"""Private Telegram chat adapter for the existing scholarship agent.

Python standard library only. Configure TELEGRAM_BOT_TOKEN privately in .env;
run one polling worker per bot token. The worker never prints tokens or chats.
"""
from __future__ import annotations

import collections
import concurrent.futures
import contextlib
import dataclasses
import json
import logging
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from agent import LABELS, MAX_QUESTION, OFFICIAL_DOMAINS, ScholarshipAgent, country_from, redact, safe_portal
from config import load_env
from knowledge import KnowledgeBase
from public_sources import load_packaged_snapshots


MAX_CHATS = 512
SESSION_TTL = 3600
REQUESTS_PER_MINUTE = 10
GLOBAL_REQUESTS_PER_MINUTE = 60
MAX_WORKERS = 4
MAX_BATCH = 20
MAX_SEND_RETRY_DELAY = 10
MAX_HISTORY = 8
LOGGER = logging.getLogger(__name__)
PUBLIC_DOMAINS = tuple(domain for domains in OFFICIAL_DOMAINS.values() for domain in domains)
PUBLIC_VERIFICATIONS = {"official_snapshot", "unverified_portal", "live_search_excerpt"}
HELP = (
    "أهلاً بك في مساعد المنح للطلاب السوريين 🎓\n"
    "اسألني بالعربية عن المنح والوثائق والأهلية والمصادر الرسمية.\n\n"
    "مثال: هل السوريون مؤهلون لمنحة MAECI الإيطالية؟\n"
    "مثال: ما الذي تغطيه منحة Stipendium Hungaricum؟\n\n"
    "لتحديد البلد: /country italy أو /country hungary أو /country romania أو /country uk\n"
    "للبحث دون بلد ثابت: /country all\n"
    "لبدء محادثة جديدة ومحو سياقها المؤقت: /reset\n"
    "للمساعدة: /help\n\n"
    "المعلومات إرشادية، وتحقق دائماً من الإعلان الرسمي قبل التقديم. لا ترسل جواز السفر أو الهوية أو رقم الهاتف. "
    "رسائلك تمر عبر Telegram، وقد ترسل الأسئلة والمقتطفات المصرح بها إلى مزود النموذج الخارجي إذا تم تفعيله. "
    "سياق المحادثة مؤقت في ذاكرة البوت ولا يتشارك بين الطلاب."
)


class TelegramError(Exception):
    """Sanitized error; never includes remote descriptions or request URLs."""

    def __init__(self, code=None, retry_after=0):
        super().__init__(f'Telegram API error ({code or "network"})')
        self.code = code
        self.retry_after = retry_after


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # A bot token is part of the URL, so never follow redirects.
        return None


class TelegramAPI:
    def __init__(self, token: str, opener=None):
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]{10,}", token or ""):
            raise ValueError("Invalid TELEGRAM_BOT_TOKEN format")
        self._token = token
        self._opener = opener
        self._thread_local = threading.local()

    def _get_opener(self):
        if self._opener is not None:
            return self._opener
        if not hasattr(self._thread_local, "opener"):
            self._thread_local.opener = urllib.request.build_opener(_NoRedirect())
        return self._thread_local.opener

    @staticmethod
    def _error(data, fallback=None):
        data = data if isinstance(data, dict) else {}
        code = data.get("error_code", fallback)
        code = code if type(code) is int else fallback
        parameters = data.get("parameters")
        retry = parameters.get("retry_after", 0) if isinstance(parameters, dict) else 0
        retry = min(120, max(0, retry)) if type(retry) is int else 0
        return TelegramError(code, retry)

    def _call(self, method, payload=None, timeout=20):
        if method not in {"getMe", "getUpdates", "sendMessage"}:
            raise ValueError("Unsupported Telegram method")
        url = f"https://api.telegram.org/bot{self._token}/{method}"
        request = urllib.request.Request(
            url, data=json.dumps(payload or {}, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST"
        )
        try:
            with self._get_opener().open(request, timeout=timeout) as response:
                reply = json.loads(response.read(2 * 1024 * 1024))
        except urllib.error.HTTPError as exc:
            try:
                body = json.loads(exc.read(64 * 1024))
            except (ValueError, OSError):
                body = {}
            finally:
                exc.close()
            raise self._error(body, exc.code) from None
        except (OSError, ValueError, UnicodeError):
            raise TelegramError() from None
        if not isinstance(reply, dict) or reply.get("ok") is not True or "result" not in reply:
            raise self._error(reply) from None
        return reply["result"]

    def get_me(self):
        result = self._call("getMe")
        if not isinstance(result, dict) or not result.get("is_bot"):
            raise TelegramError()
        return result

    def get_updates(self, offset):
        result = self._call("getUpdates", {"offset": offset, "timeout": 30, "limit": MAX_BATCH, "allowed_updates": ["message"]}, timeout=45)
        if not isinstance(result, list):
            raise TelegramError()
        return [item for item in result if isinstance(item, dict)]

    def send_text(self, chat_id, text):
        # Plain text: no Markdown/HTML injection and previews are disabled.
        self._call("sendMessage", {"chat_id": chat_id, "text": text,
                                   "link_preview_options": {"is_disabled": True}})


def split_reply(text, max_units=3900):
    """Split below Telegram's 4096 text limit, including UTF-16 emoji units."""
    text = (text or "").strip()
    while text:
        used = 0
        end = 0
        for char in text:
            units = 2 if ord(char) > 0xFFFF else 1
            if used + units > max_units:
                break
            used += units
            end += 1
        if end == len(text):
            yield text
            return
        if not end:
            return
        # Prefer splitting on a paragraph break or a space near the boundary.
        split = text.rfind("\n", max(0, end - 400), end)
        if split < max(1, end - 400):
            split = text.rfind(" ", max(0, end - 400), end)
        if split < max(1, end - 400):
            split = end
        chunk = text[:split].strip()
        if chunk:
            yield chunk
        text = text[split:].lstrip()


def _approved_links(result):
    """Expose only cited, known public official links, not private chat URLs."""
    citations = set(re.findall(r"\[(S[0-9]+)\]", str(result.get("answer", ""))))
    links = []
    for record in result.get("sources", []):
        if not isinstance(record, dict):
            continue
        reference = record.get("citation")
        url = record.get("url")
        if (record.get("kind") != "official" or record.get("verification") not in PUBLIC_VERIFICATIONS
                or reference not in citations or not isinstance(url, str) or len(url) > 1000
                or not safe_portal(url, PUBLIC_DOMAINS) or any(char.isspace() for char in url)):
            continue
        parts = urllib.parse.urlsplit(url)
        if parts.fragment or any(re.search(r"(?:token|secret|pass(?:word)?|auth|session|email|phone|key)", key, re.I)
                                 for key, _ in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)):
            continue
        if (reference, url) not in links:
            links.append((reference, url))
        if len(links) >= 8:
            break
    return links


def format_reply(result):
    answer = redact(result.get("answer"), 8000).strip()
    if not answer:
        return "لم أجد إجابة كافية. أعد صياغة سؤالك مع اسم المنحة والبلد."
    links = _approved_links(result)
    allowed = {url for _, url in links}
    # The agent may quote imported content. Remove unknown or private URLs.
    answer = re.sub(r"https?://[^\s<>\[\]]+", lambda m: m.group() if m.group().rstrip(".,،؛)") in allowed else "[رابط غير عام محجوب]", answer)
    if links:
        answer += "\n\nروابط المصادر الرسمية المذكورة:\n" + "\n".join(f"[{ref}] {url}" for ref, url in links)
    return answer


@dataclasses.dataclass
class _Session:
    last_seen: float
    country: str | None = None
    history: list = dataclasses.field(default_factory=list)
    times: collections.deque = dataclasses.field(default_factory=collections.deque)
    warned_at: float = -1e30


class TelegramBot:
    def __init__(self, api, agent, clock=time.monotonic, max_chats=MAX_CHATS, session_ttl=SESSION_TTL,
                 max_requests=REQUESTS_PER_MINUTE, max_workers=MAX_WORKERS,
                 global_requests=GLOBAL_REQUESTS_PER_MINUTE, send_sleeper=time.sleep):
        if min(max_chats, session_ttl, max_requests, max_workers, global_requests) <= 0:
            raise ValueError("Telegram session, worker and request limits must be positive")
        self.api, self.agent, self.clock = api, agent, clock
        self.max_chats, self.session_ttl, self.max_requests = max_chats, session_ttl, max_requests
        self.max_workers = min(max_workers, max_chats, MAX_BATCH)
        self.global_requests = global_requests
        self.send_sleeper = send_sleeper
        self.sessions = collections.OrderedDict()
        self._condition = threading.Condition(threading.RLock())
        self._active_chats = set()
        self._global_times = collections.deque()
        self._metrics = collections.Counter()
        self.last_update = -1

    def _metric(self, name, amount=1):
        with self._condition:
            self._metrics[name] += amount

    def metrics_snapshot(self):
        """Process-local aggregates only. Never include chat identifiers or text."""
        with self._condition:
            return {**self._metrics, "active_chats": len(self._active_chats),
                    "sessions": len(self.sessions), "workers": self.max_workers}

    def _expire_locked(self, now):
        for chat_id, state in list(self.sessions.items()):
            if chat_id not in self._active_chats and now - state.last_seen >= self.session_ttl:
                self.sessions.pop(chat_id)

    def expire_sessions(self):
        with self._condition:
            self._expire_locked(self.clock())

    @contextlib.contextmanager
    def _session(self, chat_id):
        """Pin a session for its chat's whole batch and never hold the lock over I/O."""
        with self._condition:
            while True:
                self._expire_locked(self.clock())
                if chat_id in self._active_chats:
                    self._condition.wait()
                    continue
                if chat_id not in self.sessions and len(self.sessions) >= self.max_chats:
                    evictable = next((key for key in self.sessions if key not in self._active_chats), None)
                    if evictable is None:
                        self._condition.wait()
                        continue
                    self.sessions.pop(evictable)
                break
            if chat_id not in self.sessions:
                self.sessions[chat_id] = _Session(self.clock())
            state = self.sessions[chat_id]
            state.last_seen = self.clock()
            self.sessions.move_to_end(chat_id)
            self._active_chats.add(chat_id)
        try:
            yield state
        finally:
            with self._condition:
                state.last_seen = self.clock()
                self.sessions.move_to_end(chat_id)
                self._active_chats.discard(chat_id)
                self._condition.notify_all()

    def _reserve_global_request(self):
        with self._condition:
            now = self.clock()
            while self._global_times and now - self._global_times[0] >= 60:
                self._global_times.popleft()
            if len(self._global_times) >= self.global_requests:
                self._metrics["global_limited"] += 1
                return False
            self._global_times.append(now)
            self._metrics["agent_requests"] += 1
            return True

    def _send(self, chat_id, answer):
        for piece in split_reply(answer):
            try:
                self.api.send_text(chat_id, piece)
            except TelegramError as exc:
                # 429 explicitly rejects delivery. Retry this chunk once, only
                # when the bounded delay can be honored. Network and 5xx
                # failures are ambiguous: a blind resend could duplicate it.
                if exc.code != 429 or not 0 <= exc.retry_after <= MAX_SEND_RETRY_DELAY:
                    raise
                self._metric("delivery_retries")
                self.send_sleeper(max(1, exc.retry_after))
                self.api.send_text(chat_id, piece)

    def _claim_update(self, update):
        if not isinstance(update, dict):
            return False
        update_id = update.get("update_id")
        with self._condition:
            if type(update_id) is not int or update_id <= self.last_update:
                return False
            # Reserve in ascending update order, before concurrent dispatch.
            # Duplicate suppression is process-local, not durable storage.
            self.last_update = update_id
            self._metrics["accepted_updates"] += 1
            return True

    @staticmethod
    def _message(update):
        message = update.get("message")
        if not isinstance(message, dict):
            return None
        chat = message.get("chat")
        if not isinstance(chat, dict) or chat.get("type") != "private" or type(chat.get("id")) is not int:
            return None
        sender = message.get("from")
        if isinstance(sender, dict) and sender.get("is_bot"):
            return None
        text = message.get("text")
        if not isinstance(text, str) or not text.strip():
            # Do not download, inspect or store Telegram media/attachments.
            return None
        return chat["id"], text.strip()

    def handle_update(self, update):
        """Handle one update synchronously; polling uses the bounded batch path."""
        if self._claim_update(update):
            message = self._message(update)
            if message is not None:
                chat_id, text = message
                self._handle_chat_batch(chat_id, [text])
            else:
                self._metric("ignored_updates")

    def _handle_chat_batch(self, chat_id, messages):
        # One worker per chat and one pinned session preserve FIFO and history
        # even if another chat is making a long-running model request.
        with self._session(chat_id) as state:
            for text in messages:
                try:
                    self._handle_message(chat_id, state, text)
                except TelegramError as exc:
                    self._metric("delivery_failed")
                    LOGGER.warning("telegram_delivery_failed code=%s", exc.code or "network")
                except Exception as exc:
                    self._metric("update_errors")
                    LOGGER.warning("telegram_update_failed error_type=%s", type(exc).__name__)
                finally:
                    self._metric("attempted_updates")

    def _handle_message(self, chat_id, state, text):
        now = self.clock()
        command, _, argument = text.partition(" ") if text.startswith("/") else ("", "", "")
        command = command.split("@", 1)[0].casefold()
        # Privacy commands must clear history even if the student is rate-limited.
        # Reset deliberately does not reset timestamps or bypass model budgets.
        if command == "/reset" and len(text) <= MAX_QUESTION:
            state.history.clear()
            state.country = None
            self._send(chat_id, "تم مسح سياق محادثتك واختيار البلد. يمكنك إرسال سؤال جديد.")
            return
        while state.times and now - state.times[0] >= 60:
            state.times.popleft()
        if len(state.times) >= self.max_requests:
            self._metric("chat_limited")
            if now - state.warned_at >= 30:
                state.warned_at = now
                self._send(chat_id, "أرسلت رسائل كثيرة خلال دقيقة. انتظر قليلاً ثم أعد المحاولة.")
            return
        state.times.append(now)

        if len(text) > MAX_QUESTION:
            self._send(chat_id, f"السؤال طويل جداً؛ الحد الأقصى {MAX_QUESTION} حرفاً. اختصره من فضلك.")
            return
        if text.startswith("/"):
            argument = argument.strip()
            if command in {"/start", "/help"}:
                self._send(chat_id, HELP)
            elif command == "/country":
                if argument.casefold() in {"all", "الكل", "كل"}:
                    state.country = None
                    state.history.clear()
                    self._send(chat_id, "تم إلغاء البلد الثابت؛ اذكر البلد ضمن سؤالك.")
                elif selected := country_from(argument, exact=True):
                    state.country = selected
                    state.history.clear()
                    self._send(chat_id, f"تم اختيار {LABELS[selected]}. يمكنك الآن السؤال عن منح هذا البلد.")
                else:
                    self._send(chat_id, "الخيارات: /country italy | hungary | romania | uk | all")
            else:
                self._send(chat_id, "أمر غير معروف؛ اكتب سؤالك أو استخدم /help.")
            return

        if not self._reserve_global_request():
            self._send(chat_id, "الخدمة مشغولة حالياً. حاول إرسال سؤالك بعد قليل.")
            return
        question = redact(text, MAX_QUESTION)
        started = time.perf_counter()
        try:
            result = self.agent.answer(question, country=state.country, history=list(state.history))
            if not isinstance(result, dict):
                raise ValueError("Invalid agent result")
            reply = format_reply(result)
        except Exception as exc:
            self._metric("agent_errors")
            LOGGER.warning("telegram_agent_failed error_type=%s", type(exc).__name__)
            self._send(chat_id, "تعذّر إعداد الإجابة حالياً. حاول مرة أخرى بعد قليل.")
            return
        finally:
            self._metric("answer_ms_total", round(1000 * (time.perf_counter() - started)))
        self._send(chat_id, reply)
        state.history.extend(({"role": "user", "content": redact(question, 1200)},
                              {"role": "assistant", "content": redact(reply, 1200)}))
        state.history = state.history[-MAX_HISTORY:]

    def _process_batch(self, pool, updates, offset):
        """Admit at most MAX_BATCH updates; one ordered lane per private chat."""
        ordered = sorted((u for u in updates if isinstance(u, dict) and
                          type(u.get("update_id")) is int and u["update_id"] >= offset),
                         key=lambda u: u["update_id"])[:MAX_BATCH]
        groups = {}
        next_offset = offset
        for update in ordered:
            next_offset = max(next_offset, update["update_id"] + 1)
            if not self._claim_update(update):
                continue
            message = self._message(update)
            if message is not None:
                chat_id, text = message
                groups.setdefault(chat_id, []).append(text)
            else:
                self._metric("ignored_updates")
        # The number of submitted tasks and their total updates is capped at
        # MAX_BATCH. Each task owns all updates for one chat in this batch.
        futures = [pool.submit(self._handle_chat_batch, chat_id, messages)
                   for chat_id, messages in groups.items()]
        with self._condition:
            self._metrics["batch_high_water"] = max(self._metrics["batch_high_water"], len(ordered))
        for future in futures:
            future.result()
        if ordered:
            self._metric("batches")
            metrics = self.metrics_snapshot()
            LOGGER.info("telegram_batch updates=%d chats=%d agent_requests=%d delivery_failed=%d",
                        len(ordered), len(groups), metrics.get("agent_requests", 0),
                        metrics.get("delivery_failed", 0))
        return next_offset

    def poll(self, sleeper=time.sleep):
        """Acknowledge only after bounded batch attempts finish.

        A slow response may delay the next fetch, but not the other active
        chats in this batch. No persistent inbox/outbox is maintained: a crash
        before offset acknowledgement may replay a reply, and delivery failures
        are reported as best-effort. Network-ambiguous sends are never retried.
        """
        delay = 1
        offset = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=self.max_workers,
                                                   thread_name_prefix="telegram-chat") as pool:
            while True:
                self.expire_sessions()
                try:
                    updates = self.api.get_updates(offset)
                except TelegramError as exc:
                    if exc.code in {401, 403, 409}:
                        # Invalid token or another active poller/webhook. Do not
                        # alter existing webhook configuration automatically.
                        LOGGER.warning("telegram_poll_stopped code=%s check_token_or_duplicate_workers", exc.code)
                        return 1
                    self._metric("poll_errors")
                    LOGGER.warning("telegram_poll_failed code=%s retrying", exc.code or "network")
                    sleeper(max(delay, exc.retry_after))
                    delay = min(delay * 2, 30)
                    continue
                delay = 1
                offset = self._process_batch(pool, updates, offset)


def _env_limit(name, default, maximum):
    try:
        value = int(os.environ.get(name, str(default)))
        if not 1 <= value <= maximum:
            raise ValueError
        return value
    except ValueError:
        LOGGER.warning("telegram_invalid_config setting=%s using_default=%d", name, default)
        return default


def main():
    # Opt in to our aggregate telemetry, not verbose third-party HTTP logs.
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")
    LOGGER.setLevel(logging.INFO)
    load_env()
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        print("Set TELEGRAM_BOT_TOKEN in the private .env file first.", file=sys.stderr)
        return 2
    try:
        api = TelegramAPI(token)
        me = api.get_me()
    except (TelegramError, ValueError):
        print("Cannot connect to Telegram. Check the token and network; do not share your token.", file=sys.stderr)
        return 1
    kb = KnowledgeBase()
    load_packaged_snapshots(kb)
    bot = TelegramBot(api, ScholarshipAgent(kb),
                      max_workers=_env_limit("TELEGRAM_WORKERS", MAX_WORKERS, 16),
                      global_requests=_env_limit("TELEGRAM_GLOBAL_REQUESTS_PER_MINUTE",
                                                 GLOBAL_REQUESTS_PER_MINUTE, 600))
    username = me.get("username", "")
    label = f" (@{username})" if isinstance(username, str) and re.fullmatch(r"[A-Za-z0-9_]{1,64}", username) else ""
    print(f"Scholarship Telegram bot connected{label}. Press Ctrl+C to stop.", flush=True)
    try:
        return bot.poll()
    except KeyboardInterrupt:
        print("Telegram bot stopped.", flush=True)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
