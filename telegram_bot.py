"""Private Telegram chat adapter for the existing scholarship agent.

Python standard library only. Configure TELEGRAM_BOT_TOKEN privately in .env;
run one polling worker per bot token. The worker never prints tokens or chats.
"""
from __future__ import annotations

import collections
import dataclasses
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from agent import LABELS, OFFICIAL_DOMAINS, ScholarshipAgent, country_from, redact, safe_portal
from config import load_env
from knowledge import KnowledgeBase
from public_sources import load_packaged_snapshots


MAX_QUESTION = 3500
MAX_CHATS = 512
SESSION_TTL = 3600
REQUESTS_PER_MINUTE = 10
MAX_HISTORY = 8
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
        self._opener = opener or urllib.request.build_opener(_NoRedirect())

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
            with self._opener.open(request, timeout=timeout) as response:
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
        result = self._call("getUpdates", {"offset": offset, "timeout": 30, "limit": 20, "allowed_updates": ["message"]}, timeout=45)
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
                 max_requests=REQUESTS_PER_MINUTE):
        self.api, self.agent, self.clock = api, agent, clock
        self.max_chats, self.session_ttl, self.max_requests = max_chats, session_ttl, max_requests
        self.sessions = collections.OrderedDict()
        self.last_update = -1

    def _session(self, chat_id, now):
        while self.sessions:
            first, state = next(iter(self.sessions.items()))
            if now - state.last_seen < self.session_ttl:
                break
            self.sessions.pop(first)
        if chat_id not in self.sessions:
            while len(self.sessions) >= self.max_chats:
                self.sessions.popitem(last=False)
            self.sessions[chat_id] = _Session(now)
        state = self.sessions[chat_id]
        state.last_seen = now
        self.sessions.move_to_end(chat_id)
        return state

    def _send(self, chat_id, answer):
        for piece in split_reply(answer):
            self.api.send_text(chat_id, piece)

    def handle_update(self, update):
        if not isinstance(update, dict):
            return
        update_id = update.get("update_id")
        if type(update_id) is not int or update_id <= self.last_update:
            return
        # Acknowledging an attempted update prevents duplicate answers if a
        # send timed out after Telegram accepted it. State is in-memory only.
        self.last_update = update_id
        message = update.get("message")
        if not isinstance(message, dict):
            return
        chat = message.get("chat")
        if not isinstance(chat, dict) or chat.get("type") != "private" or type(chat.get("id")) is not int:
            return
        sender = message.get("from")
        if isinstance(sender, dict) and sender.get("is_bot"):
            return
        chat_id = chat["id"]
        text = message.get("text")
        if not isinstance(text, str) or not text.strip():
            # Do not download, inspect or store Telegram media/attachments.
            return
        text = text.strip()
        now = self.clock()
        state = self._session(chat_id, now)
        while state.times and now - state.times[0] >= 60:
            state.times.popleft()
        if len(state.times) >= self.max_requests:
            if now - state.warned_at >= 30:
                state.warned_at = now
                self._send(chat_id, "أرسلت رسائل كثيرة خلال دقيقة. انتظر قليلاً ثم أعد المحاولة.")
            return
        state.times.append(now)

        if len(text) > MAX_QUESTION:
            self._send(chat_id, f"السؤال طويل جداً؛ الحد الأقصى {MAX_QUESTION} حرفاً. اختصره من فضلك.")
            return
        if text.startswith("/"):
            command, _, argument = text.partition(" ")
            command = command.split("@", 1)[0].casefold()
            argument = argument.strip()
            if command in {"/start", "/help"}:
                self._send(chat_id, HELP)
            elif command == "/reset":
                state.history.clear()
                state.country = None
                self._send(chat_id, "تم مسح سياق محادثتك واختيار البلد. يمكنك إرسال سؤال جديد.")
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

        question = redact(text, MAX_QUESTION)
        try:
            result = self.agent.answer(question, country=state.country, history=list(state.history))
            if not isinstance(result, dict):
                raise ValueError("Invalid agent result")
            reply = format_reply(result)
        except Exception:
            self._send(chat_id, "تعذّر إعداد الإجابة حالياً. حاول مرة أخرى بعد قليل.")
            return
        self._send(chat_id, reply)
        state.history.extend(({"role": "user", "content": redact(question, 1200)},
                              {"role": "assistant", "content": redact(reply, 1200)}))
        state.history = state.history[-MAX_HISTORY:]

    def poll(self, sleeper=time.sleep):
        delay = 1
        offset = 0
        while True:
            try:
                updates = self.api.get_updates(offset)
            except TelegramError as exc:
                if exc.code in {401, 403, 409}:
                    # Invalid token or another active poller/webhook. Do not
                    # alter existing webhook configuration automatically.
                    print(f"Polling stopped: Telegram reported code {exc.code}. Check token or duplicate workers.", flush=True)
                    return 1
                print("Telegram connection unavailable; retrying.", flush=True)
                sleeper(max(delay, exc.retry_after))
                delay = min(delay * 2, 30)
                continue
            delay = 1
            updates = [u for u in updates if type(u.get("update_id")) is int]
            for update in sorted(updates, key=lambda u: u["update_id"]):
                update_id = update["update_id"]
                if update_id < offset:
                    continue
                try:
                    self.handle_update(update)
                except TelegramError as exc:
                    # A blocked bot or failed reply affects this chat only.
                    # No chat IDs, message bodies or URL are printed.
                    print(f"Telegram reply not delivered (code {exc.code or 'network'}).", flush=True)
                    if exc.retry_after:
                        sleeper(exc.retry_after)
                offset = max(offset, update_id + 1)


def main():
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
    bot = TelegramBot(api, ScholarshipAgent(kb))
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
