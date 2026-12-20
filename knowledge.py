"""Local scholarship knowledge base and authorized conversation import.

No network dependencies by default. Source types and publication dates are preserved;
the built-in portal directory is not a live verification of scholarship terms.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import threading
import unicodedata
from contextlib import contextmanager
from datetime import date as Date, datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

_LOG = logging.getLogger(__name__)

_COUNTRIES = {
    "italy": ("italy", "italia", "إيطاليا", "ايطاليا", "ايطالي", "إيطالي", "ايطالية"),
    "hungary": ("hungary", "magyarorszag", "هنغاريا", "هنجاريا", "المجر", "مجر"),
    "romania": ("romania", "رومانيا", "رومانية", "روماني"),
    "uk": ("uk", "united kingdom", "britain", "england", "بريطانيا", "المملكة المتحدة", "إنجلترا", "انجلترا"),
    "general": ("general", "global", "all", "international", "عام", "عالمي", "دولي", "كل الدول"),
}

_SEEDS = [
    ("Study in Italy", "italy", "https://studyinitaly.esteri.it/", "دليل بوابة المنح الرسمية لإيطاليا. استخدم الموقع للتأكد من إعلان المنحة، الشروط، أهلية الطالب السوري، المستندات، المواعيد وطريقة التقديم. Scholarship applications, eligibility, documents and deadlines."),
    ("Universitaly", "italy", "https://www.universitaly.it/", "بوابة مرجعية للتعليم العالي في إيطاليا والتحقق من إجراءات القبول الجامعي والتقديم المسبق. University admission, pre-enrollment, universities and applications."),
    ("Stipendium Hungaricum", "hungary", "https://stipendiumhungaricum.hu/", "بوابة برنامج المنح في هنغاريا. راجع الإعلان الحالي لتحديد أهلية البلد والشروط والمستندات والتخصصات والمواعيد. Scholarship applications, eligibility, documents and deadlines."),
    ("Study in Romania", "romania", "https://studyinromania.gov.ro/", "بوابة مرجعية للدراسة في رومانيا. تحقق من إعلانات المنح والشروط والمستندات والمواعيد من الجهة المانحة. Scholarship, admission, eligibility and applications."),
    ("Chevening", "uk", "https://www.chevening.org/", "بوابة مرجعية لمنحة Chevening في بريطانيا. تحقق من الأهلية ومتطلبات البرنامج الخاصة بكل بلد ودورة تقديم. Scholarship, masters, eligibility and applications."),
]

_DIACRITICS = re.compile(r"[\u0610-\u061a\u064b-\u065f\u0670\u06d6-\u06ed\u0640]")
_AR_MAP = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه"})
_DIGITS_MAP = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_STOP = set("في من الي الى عن علي على او و او هو هي انا انت بي ما هل كيف شو شلون ممكن يلي اللي اذا بدي عندي بس مع the a an to for in of and or i me my is are how what which can do does you your".split())
_SYNONYMS = {
    "منحه": "scholarship", "المنحه": "scholarship", "منح": "scholarship", "المنح": "scholarship", "scholarships": "scholarship",
    "تقديم": "application", "التقديم": "application", "قدم": "application", "apply": "application", "applications": "application",
    "قبول": "admission", "القبول": "admission", "accepted": "admission",
    "اوراق": "documents", "الاوراق": "documents", "وثائق": "documents", "مستندات": "documents", "المستندات": "documents", "document": "documents",
    "موعد": "deadline", "مواعيد": "deadline", "المواعيد": "deadline", "اخر": "deadline", "deadlines": "deadline",
    "شروط": "eligibility", "الشروط": "eligibility", "اهليه": "eligibility", "الاهليه": "eligibility", "eligible": "eligibility",
    "جامعه": "university", "الجامعه": "university", "جامعات": "university", "universities": "university",
    "ماستر": "masters", "ماجستير": "masters", "master": "masters", "bachelor": "bachelors", "بكالوريوس": "bachelors",
    "فيزا": "visa", "تاشيره": "visa", "التاشيره": "visa", "visas": "visa",
    "سوريا": "syria", "سوري": "syria", "سوريين": "syria", "السوريين": "syria", "السوري": "syria", "syrian": "syria", "syrians": "syria",
    "ترجمه": "translation", "مترجم": "translation", "تصديق": "legalization", "التصديق": "legalization", "authentication": "legalization",
}


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", str(text or "")).casefold().translate(_AR_MAP).translate(_DIGITS_MAP)
    return _DIACRITICS.sub("", text)


def canonical_country(country: str | None) -> str:
    value = normalize(country).strip()
    if not value:
        return "general"
    for key, aliases in _COUNTRIES.items():
        if value == key or value in {normalize(alias) for alias in aliases}:
            return key
    raise ValueError("Unsupported country; choose Italy, Hungary, Romania, UK or general.")


def _token_sequence(text: str) -> list[str]:
    words = re.findall(r"[\w]+", normalize(text), flags=re.UNICODE)
    out = []
    for word in words:
        if len(word) < 2 or word in _STOP:
            continue
        out.append(_SYNONYMS.get(word, word))
    return out


_COUNTRY_TERMS = frozenset(word for aliases in _COUNTRIES.values() for alias in aliases for word in _token_sequence(alias))


def _fts_text(text: str) -> str:
    """Normalize and expand shared Arabic/English vocabulary once, at indexing."""
    return " ".join(_token_sequence(text))


def _query_terms(query: str) -> list[str]:
    terms = list(dict.fromkeys(_token_sequence(query)))
    # A country selection is scope, not evidence that a record answers a topic.
    # Keep literal country names only for actual country-only queries.
    topical = [term for term in terms if term not in _COUNTRY_TERMS]
    return (topical or terms)[:64]


_EMAIL = re.compile(r"\b[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+\b")
_PHONE = re.compile(r"(?<!\w)(?:\+|00)?[\d٠-٩۰-۹](?:[\s().-]*[\d٠-٩۰-۹]){7,15}(?!\w)")
_HANDLE = re.compile(r"(?<![\w@])@[A-Za-z0-9_]{3,32}\b")
_IDENTITY = re.compile(r"(?:passport(?:\s+(?:number|no\.?))?|رقم\s*(?:الجواز|جواز\s*السفر|الهوي[هة]|الهويه))\s*[:#=]+\s*[A-Za-z0-9٠-٩۰-۹-]{5,30}", re.I)
_PRIVATE_INVITE = re.compile(r"https?://(?:chat\.whatsapp\.com/\S+|t\.me/(?:\+|joinchat/)\S+)", re.I)
_COMMON_FILE = re.compile(r"(?:<Media omitted>|\u200e?image omitted|\u200e?video omitted|\u200e?document omitted|\u200e?audio omitted|تم حذف الوسائط)", re.I)


def redact(text: str) -> str:
    """Remove common contacts/IDs; arbitrary names in message bodies still need review."""
    text = _PRIVATE_INVITE.sub("[رابط خاص محذوف]", str(text))
    text = _EMAIL.sub("[بريد محذوف]", text)
    def redact_number(match):
        value = match.group().translate(_DIGITS_MAP)
        if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[-.]\d{1,2}[-.]\d{4}", value) and _date(value):
            return match.group()
        return "[رقم محذوف]"
    text = _PHONE.sub(redact_number, text)
    text = _HANDLE.sub("[معرف محذوف]", text)
    text = _IDENTITY.sub("[معرف شخصي محذوف]", text)
    return text.strip()


def _safe_url(value: str | None) -> str | None:
    if not value:
        return None
    try:
        p = urlsplit(str(value).strip())
        if p.scheme not in {"http", "https"} or not p.netloc or p.username or p.password:
            return None
        if p.hostname in {"chat.whatsapp.com"} or (p.hostname in {"t.me", "telegram.me"} and (p.path.startswith("/+") or p.path.startswith("/joinchat/"))):
            return None
        # Fragment and query can expose personal session or invite information.
        return urlunsplit((p.scheme, p.netloc, p.path, "", ""))
    except ValueError:
        return None


def _date(value: str | None) -> str | None:
    if not value:
        return None
    value = str(value).translate(_DIGITS_MAP).strip()
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        pass
    # Day-first is conventional for many Arabic and European WhatsApp exports.
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%d.%m.%Y", "%d.%m.%y", "%d-%m-%Y", "%d-%m-%y", "%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            pass
    return None


_WA_TIMESTAMP = re.compile(
    r"^[\u200e\u200f\ufeff\s]*\[?([\d٠-٩۰-۹]{1,4}[/.-][\d٠-٩۰-۹]{1,2}[/.-][\d٠-٩۰-۹]{1,4})[,،]?\s+[^\n\]]*?"
    r"(?:\]\s*|\s+[-–]\s+)(.*)$"
)


def _whatsapp_records(text: str) -> list[tuple[str | None, str]]:
    """Extract dates and message content while discarding sender identifiers."""
    records: list[tuple[str | None, str]] = []
    current_date: str | None = None
    current: list[str] = []
    saw_timestamp = False
    def flush() -> None:
        msg = redact("\n".join(current))
        if msg and not _COMMON_FILE.fullmatch(msg):
            records.append((current_date, msg))
    for line in text.splitlines():
        m = _WA_TIMESTAMP.match(line)
        if m:
            flush()
            saw_timestamp = True
            current_date = _date(m.group(1))
            rest = m.group(2).strip()
            # Typical exports use `Sender: message`; ignore system events.
            before, sep, body = rest.partition(": ")
            current = [body] if sep and len(before) <= 100 else []
        elif current:
            current.append(line)
        elif not saw_timestamp and line.strip():
            current = [line]
    flush()
    return records


def _telegram_text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(_telegram_text(v) for v in value)
    if isinstance(value, dict):
        return _telegram_text(value.get("text", ""))
    return ""


def _telegram_id(value) -> str | None:
    # IDs are only used transiently to join replies in the uploaded export.
    if type(value) is int and value > 0:
        return str(value)
    if isinstance(value, str) and 0 < len(value) <= 20 and value.isascii() and value.isdigit():
        return str(int(value))
    return None


def _telegram_chunks(messages, size=950, context_size=350):
    """Keep explicit reply pairs (even days apart), not unrelated adjacent messages.

    An excerpt of the parent is repeated in each bounded reply chunk. Long
    parents also get their own complete chunks, and raw IDs/senders are never
    persisted. No graph traversal is necessary, so cycles cannot hang imports.
    """
    records = []
    by_id = {}
    total_chars = 0
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("type", "message") != "message":
            continue
        raw = _telegram_text(msg.get("text", ""))
        total_chars += len(raw)
        if total_chars > 3_000_000:
            raise ValueError("Import is too large; split it into smaller files.")
        body = redact(raw)
        if not body or _COMMON_FILE.fullmatch(body):
            continue
        record = (_telegram_id(msg.get("id")), _telegram_id(msg.get("reply_to_message_id")), _date(msg.get("date")), body)
        records.append(record)
        if record[0] is not None:
            by_id.setdefault(record[0], record)
    parents = {reply_id for record_id, reply_id, _, _ in records if reply_id != record_id and reply_id in by_id}
    for record_id, reply_id, message_date, body in records:
        parent = by_id.get(reply_id) if reply_id != record_id else None
        if parent:
            _, _, parent_date, parent_body = parent
            if len(parent_body) > context_size:
                half = (context_size - 1) // 2
                parent_body = parent_body[:half] + "…" + parent_body[-half:]
            prefix = "الرسالة السابقة" + (f" ({parent_date})" if parent_date else "") + ":\n" + parent_body + "\nالرد:\n"
            if len(prefix) + len(body) <= size:
                yield message_date, prefix + body
            else:
                available = max(1, size - len(prefix) - 32)
                count = (len(body) + available - 1) // available
                for i, offset in enumerate(range(0, len(body), available), 1):
                    yield message_date, prefix + f"[جزء {i}/{count}]\n" + body[offset:offset + available]
        elif record_id not in parents or len(body) > context_size:
            # A short root is already preserved verbatim in its children's
            # chunks; don't rank it separately above the actual reply.
            if len(body) <= size:
                yield message_date, body
            else:
                available = max(1, size - 32)
                count = (len(body) + available - 1) // available
                for i, offset in enumerate(range(0, len(body), available), 1):
                    yield message_date, f"[جزء {i}/{count}]\n" + body[offset:offset + available]


def _chunks(records: list[tuple[str | None, str]], size: int = 950) -> list[tuple[str | None, str]]:
    """Keep nearby replies together, overlapping one message between chunks."""
    result: list[tuple[str | None, str]] = []
    current: list[str] = []
    current_date: str | None = None
    for d, message in records:
        message = message.strip()
        if not message:
            continue
        # Segment unusually long messages without losing their content.
        for part in (message[i:i + size] for i in range(0, len(message), size)):
            if current and (d != current_date or len("\n".join(current)) + len(part) + 1 > size):
                result.append((current_date, "\n".join(current)))
                previous = current[-1] if d == current_date and len(current[-1]) + len(part) + 1 <= size else None
                current = [previous] if previous else []
            current_date = d
            current.append(part)
    if current:
        result.append((current_date, "\n".join(current)))
    return result


_LOCAL_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
_OPENAI_MODEL = "text-embedding-3-small"
_SEMANTIC_MIN = 0.35
_SEMANTIC_CANDIDATES = 128
_SEMANTIC_NEW_MAX = 32


def _enabled(name: str) -> bool:
    return os.environ.get(name, "").strip().casefold() in {"1", "true", "yes", "on"}


def _unit_vector(value) -> list[float]:
    """Validate and L2-normalize real embedding vectors before caching/scoring."""
    vector = [float(x) for x in value]
    if not 1 <= len(vector) <= 4096 or any(not math.isfinite(x) for x in vector):
        raise ValueError("Invalid vector shape or values")
    norm = math.sqrt(math.fsum(x * x for x in vector))
    if not norm or not math.isfinite(norm):
        raise ValueError("Invalid vector norm")
    return [x / norm for x in vector]


class LocalEmbedder:
    """A real multilingual SentenceTransformer; model files must already be local.

    No auto-download, remote model code, or external document requests are used.
    """
    external = False

    def __init__(self, model_name: str):
        from sentence_transformers import SentenceTransformer
        self.cache_key = "local:" + model_name
        self.model = SentenceTransformer(model_name, local_files_only=True, trust_remote_code=False)

    def encode(self, texts: list[str]):
        return self.model.encode(texts, batch_size=32, normalize_embeddings=True, show_progress_bar=False)


class OpenAIEmbedder:
    """Optional external provider. KnowledgeBase restricts it to public seeds."""
    external = True

    def __init__(self, model_name: str):
        from openai import OpenAI
        self.cache_key = "openai:" + model_name
        self.model_name = model_name
        self.client = OpenAI(timeout=20, max_retries=1)

    def encode(self, texts: list[str]):
        result = self.client.embeddings.create(model=self.model_name, input=texts)
        return [item.embedding for item in sorted(result.data, key=lambda row: row.index)]


class KnowledgeBase:
    def __init__(self, db_path=None, *, embedder=None):
        """Optional embedder injection implements encode(list[str]) and cache_key.

        Injectable providers default to local; mark external=True to apply the
        same external opt-in and public-seeds-only restriction as OpenAI.
        """
        self.db_path = Path(db_path) if db_path is not None else Path(__file__).resolve().parent / "data" / "knowledge.sqlite3"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._embedding_lock = threading.Lock()
        self._embedder = embedder
        self._provider = "injected" if embedder is not None else os.environ.get("SCHOLARSHIP_EMBEDDINGS_PROVIDER", "off").strip().casefold()
        if not self._provider:
            self._provider = "off"
        self._model_name = os.environ.get("SCHOLARSHIP_EMBEDDINGS_MODEL", "").strip() or (_OPENAI_MODEL if self._provider == "openai" else _LOCAL_MODEL)
        self._external = self._provider == "openai" or bool(getattr(embedder, "external", False))
        self._external_allowed = _enabled("SCHOLARSHIP_ALLOW_EXTERNAL_EMBEDDINGS")
        self._embedding_key = (str(getattr(embedder, "cache_key", "injected:" + type(embedder).__module__ + "." + type(embedder).__qualname__))
                               if embedder is not None else self._provider + ":" + self._model_name)
        self._embedding_status = "disabled" if self._provider == "off" else "configured"
        self._embedding_load_failed = False
        if self._provider not in {"off", "local", "openai", "injected"} or (self._external and not self._external_allowed):
            self._embedding_status = "unavailable"
            self._embedding_load_failed = True
        try:
            self._embedding_max_new = min(_SEMANTIC_NEW_MAX, max(1, int(os.environ.get("SCHOLARSHIP_EMBEDDINGS_MAX_NEW", str(_SEMANTIC_NEW_MAX)))))
        except ValueError:
            self._embedding_max_new = _SEMANTIC_NEW_MAX
        with self._connect() as conn:
            # WAL enables reads during imports. Acquire the write lock before
            # checking the schema so two processes cannot race the migration.
            if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("""CREATE TABLE IF NOT EXISTS sources (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, country TEXT NOT NULL,
                kind TEXT NOT NULL CHECK(kind IN ('official','community')),
                text TEXT NOT NULL, url TEXT, date TEXT, verification TEXT NOT NULL,
                imported_at TEXT NOT NULL)""")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_sources_country_kind ON sources(country,kind)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_sources_scope_date ON sources(country,kind,date DESC,id)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_sources_snapshot_identity ON sources(country,url,date) WHERE verification='official_snapshot'")
            conn.execute("""CREATE TABLE IF NOT EXISTS source_embeddings (
                source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
                model_key TEXT NOT NULL, vector TEXT NOT NULL,
                PRIMARY KEY(source_id, model_key))""")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_source_embeddings_model ON source_embeddings(model_key)")
            self._ensure_search_index(conn)
            for title, country, url, text in _SEEDS:
                self._insert(conn, title, country, "official", text, url, None, "unverified_portal")

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.create_function("masar_index_terms", 1, _fts_text, deterministic=True)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    @staticmethod
    def _ensure_search_index(conn):
        """Versioned FTS migration; no per-search backfill or tokenizer work.

        sources remains the sole authoritative store. Index writes happen in
        the same transaction through triggers on app-owned SQLite connections.
        """
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_terms_v1'").fetchone()
        try:
            conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS source_terms_v1 USING fts5(title_terms, body_terms, tokenize='unicode61')")
        except sqlite3.OperationalError as exc:
            if "no such module" in str(exc).lower():
                raise RuntimeError("SQLite FTS5 support is required for indexed scholarship search; install an FTS5-enabled Python build.") from None
            raise
        if not exists:
            conn.execute("INSERT INTO source_terms_v1(rowid,title_terms,body_terms) SELECT rowid,masar_index_terms(title),masar_index_terms(text) FROM sources")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS masar_index_insert_v1 AFTER INSERT ON sources BEGIN
            INSERT INTO source_terms_v1(rowid,title_terms,body_terms)
            VALUES (new.rowid,masar_index_terms(new.title),masar_index_terms(new.text)); END""")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS masar_index_delete_v1 AFTER DELETE ON sources BEGIN
            DELETE FROM source_terms_v1 WHERE rowid=old.rowid; END""")
        conn.execute("""CREATE TRIGGER IF NOT EXISTS masar_index_update_v1 AFTER UPDATE ON sources BEGIN
            DELETE FROM source_terms_v1 WHERE rowid=old.rowid;
            INSERT INTO source_terms_v1(rowid,title_terms,body_terms)
            VALUES (new.rowid,masar_index_terms(new.title),masar_index_terms(new.text)); END""")

    @staticmethod
    def _source_id(title, country, kind, text, url, date):
        return "S-" + hashlib.sha256(json.dumps([title, country, kind, text, url, date], ensure_ascii=False).encode()).hexdigest()[:24]

    @staticmethod
    def _insert(conn, title, country, kind, text, url, date, verification):
        source_id = KnowledgeBase._source_id(title, country, kind, text, url, date)
        result = conn.execute("INSERT OR IGNORE INTO sources VALUES (?,?,?,?,?,?,?,?,?)",
                              (source_id, title, country, kind, text, url, date, verification, Date.today().isoformat()))
        return result.rowcount

    @staticmethod
    def _validate(title, country, kind, consent, source_url):
        if consent is not True:
            raise ValueError("Import requires confirmation that the uploader is authorized to share these records.")
        title = redact(str(title or "")).strip()[:200]
        if not title:
            raise ValueError("Source title is required.")
        country = canonical_country(country)
        if kind not in {"official", "community"}:
            raise ValueError("Source kind must be official or community.")
        url = _safe_url(source_url)
        if kind == "official" and not url:
            raise ValueError("Official imports require a public official source URL for attribution.")
        return title, country, url

    def import_text(self, text, title, country, kind, consent, source_url=None):
        title, country, url = self._validate(title, country, kind, consent, source_url)
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Text is required.")
        if len(text) > 3_000_000:
            raise ValueError("Import is too large; split it into smaller files.")
        if kind == "community":
            records = _whatsapp_records(text)
        else:
            records = [(None, redact(text))]
        verification = "community_report" if kind == "community" else "user_supplied_official_unverified"
        with self._connect() as conn:
            return sum(self._insert(conn, title, country, kind, chunk, url, d, verification) for d, chunk in _chunks(records))

    def import_public_snapshot(self, text, title, country, source_url, checked_at):
        """Internal curated official page snapshot, not a live result.

        Only use this from a reviewed public dataset or trusted admin CLI. The
        date records when the page was checked, not a publication/deadline.
        Never expose this method as a general user import operation.
        """
        title, country, url = self._validate(title, country, "official", True, source_url)
        if not isinstance(text, str) or not text.strip() or len(text) > 3_000_000:
            raise ValueError("A public snapshot must contain nonempty text (up to 3 MB).")
        if not isinstance(checked_at, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", checked_at):
            raise ValueError("Public snapshot checked_at must be an ISO date (YYYY-MM-DD).")
        checked_at = Date.fromisoformat(checked_at).isoformat()
        chunks = _chunks([(checked_at, redact(text))])
        expected = {self._source_id(title, country, "official", chunk, url, d) for d, chunk in chunks}
        with self._connect() as conn:
            # Serialize competing updates and retain unchanged chunks/cache entries.
            # The scope is deliberately limited to a curated snapshot identity, not
            # user imports, community messages, another country, or another date.
            conn.execute("BEGIN IMMEDIATE")
            existing = {row[0] for row in conn.execute("SELECT id FROM sources WHERE kind='official' AND verification='official_snapshot' AND country=? AND url=? AND date=?",
                                                        (country, url, checked_at))}
            stale = existing - expected
            conn.executemany("DELETE FROM sources WHERE id=? AND verification='official_snapshot'", [(source_id,) for source_id in stale])
            inserted = sum(self._insert(conn, title, country, "official", chunk, url, d, "official_snapshot") for d, chunk in chunks)
            return max(inserted, len(stale))

    def import_telegram(self, payload, title, country, consent, source_url=None):
        title, country, url = self._validate(title, country, "community", consent, source_url)
        if isinstance(payload, str):
            if len(payload) > 3_000_000:
                raise ValueError("Import is too large; split it into smaller files.")
            payload = json.loads(payload)
        messages = payload.get("messages") if isinstance(payload, dict) else payload
        if not isinstance(messages, list) or len(messages) > 30_000:
            raise ValueError("Expected a Telegram export containing a messages array (up to 30,000 messages).")
        with self._connect() as conn:
            return sum(self._insert(conn, title, country, "community", chunk, url, d, "community_report") for d, chunk in _telegram_chunks(messages))

    def _get_embedder(self):
        if self._provider == "off" or self._embedding_load_failed:
            return None
        if self._embedder is not None:
            return self._embedder
        try:
            self._embedder = LocalEmbedder(self._model_name) if self._provider == "local" else OpenAIEmbedder(self._model_name)
            return self._embedder
        except Exception as exc:
            # Optional dependency/model/key unavailable. No exception text is
            # exposed, since providers can produce credential-bearing errors.
            _LOG.warning("Embedding provider unavailable: %s", type(exc).__name__)
            self._embedding_status = "unavailable"
            self._embedding_load_failed = True
            return None

    def _semantic_eligible(self, row):
        # An uploaded record labelled "official" is still untrusted/private.
        # External embedding is limited to the built-in public portal directory.
        return not self._external or row["verification"] == "unverified_portal"

    def _cached_vectors(self, source_ids: list[str]) -> dict[str, list[float]]:
        vectors = {}
        with self._connect() as conn:
            for start in range(0, len(source_ids), 400):
                batch = source_ids[start:start + 400]
                sql = "SELECT source_id, vector FROM source_embeddings WHERE model_key=? AND source_id IN (" + ",".join("?" for _ in batch) + ")"
                for row in conn.execute(sql, [self._embedding_key, *batch]):
                    try:
                        vectors[row["source_id"]] = _unit_vector(json.loads(row["vector"]))
                    except (TypeError, ValueError, OverflowError):
                        # Corrupted or incompatible cache entries are rebuilt.
                        continue
        return vectors

    def _semantic_scores(self, rows, query: str, lexical: dict) -> dict[str, float]:
        if self._provider == "off" or not rows:
            return {}
        candidates = [row for row in rows if self._semantic_eligible(row)][:_SEMANTIC_CANDIDATES]
        if not candidates:
            return {}
        # An optional slow model must not serialize unrelated student requests.
        # Concurrent searches use the indexed lexical path instead of queueing.
        if not self._embedding_lock.acquire(blocking=False):
            return {}
        try:
            embedder = self._get_embedder()
            if embedder is None:
                return {}
            try:
                # Do not persist query vectors. External queries are explicitly
                # opted in and still have common contact/ID patterns removed.
                query_text = redact(query) if self._external else query
                query_vector = _unit_vector(embedder.encode([query_text])[0])
                cached = self._cached_vectors([row["id"] for row in candidates])
                cached = {key: value for key, value in cached.items() if len(value) == len(query_vector)}
                missing = [row for row in candidates if row["id"] not in cached]
                # Limit synchronous cold-start work; prioritize indexed lexical
                # hits before the bounded recent-source semantic pool.
                missing.sort(key=lambda row: (-lexical.get(row["id"], 0.0), row["id"]))
                missing = missing[:self._embedding_max_new]
                for start in range(0, len(missing), 32):
                    batch = missing[start:start + 32]
                    generated = list(embedder.encode([row["title"] + "\n" + row["text"] for row in batch]))
                    if len(generated) != len(batch):
                        raise ValueError("Invalid embedding count")
                    updates = {}
                    for row, raw in zip(batch, generated):
                        vector = _unit_vector(raw)
                        if len(vector) != len(query_vector):
                            raise ValueError("Incompatible embedding dimensions")
                        updates[row["id"]] = vector
                    with self._connect() as conn:
                        conn.executemany("INSERT OR REPLACE INTO source_embeddings(source_id,model_key,vector) VALUES (?,?,?)",
                            [(source_id, self._embedding_key, json.dumps(vector, separators=(",", ":"))) for source_id, vector in updates.items()])
                    cached.update(updates)
                self._embedding_status = "ready"
                return {source_id: max(-1.0, min(1.0, math.fsum(a * b for a, b in zip(query_vector, vector))))
                        for source_id, vector in cached.items()}
            except Exception as exc:
                # Preserve the offline lexical path even if an optional model,
                # external API, or embedding cache fails during retrieval.
                _LOG.warning("Semantic scoring unavailable: %s", type(exc).__name__)
                self._embedding_status = "unavailable"
                return {}
        finally:
            self._embedding_lock.release()

    def search(self, query, country=None, kind=None, limit=6):
        limit = max(0, min(int(limit), 50))
        if not str(query or "").strip() or not limit:
            return []
        query_terms = _query_terms(query)
        params = []
        clauses = []
        if country and canonical_country(country) != "general":
            clauses.append("s.country IN (?, 'general')")
            params.append(canonical_country(country))
        if kind and kind != "all":
            if kind not in {"official", "community"}:
                raise ValueError("Invalid source kind.")
            clauses.append("s.kind = ?")
            params.append(kind)
        rows_by_id = {}
        lexical = {}
        with self._connect() as conn:
            if query_terms:
                # All tokens come from our tokenizer; quotes are still escaped
                # and the MATCH expression is a bound SQL value, not SQL text.
                match = " OR ".join('"' + term.replace('"', '""') + '"' for term in query_terms)
                filters = ["source_terms_v1 MATCH ?", *clauses]
                sql = ("SELECT s.*,bm25(source_terms_v1,2.0,1.0) AS fts_rank "
                       "FROM source_terms_v1 JOIN sources AS s ON s.rowid=source_terms_v1.rowid WHERE "
                       + " AND ".join(filters)
                       + " ORDER BY fts_rank, s.country='general', s.kind!='official', s.date DESC, s.id LIMIT ?")
                for result in conn.execute(sql, [match, *params, min(200, max(32, limit * 4))]):
                    row = dict(result)
                    lexical[row["id"]] = max(-row.pop("fts_rank"), 1e-12)
                    rows_by_id[row["id"]] = row
            if self._provider != "off" and not self._embedding_load_failed:
                # Without a separate vector index, cap semantic work to lexical
                # hits plus recent eligible sources. Lexical mode never reads
                # these supplemental rows.
                scope = clauses + (["s.verification='unverified_portal'"] if self._external else [])
                sql = "SELECT s.* FROM sources AS s" + (" WHERE " + " AND ".join(scope) if scope else "")
                sql += " ORDER BY s.date DESC, s.rowid DESC LIMIT ?"
                for result in conn.execute(sql, [*params, _SEMANTIC_CANDIDATES]):
                    row = dict(result)
                    rows_by_id.setdefault(row["id"], row)
        rows = list(rows_by_id.values())
        semantic = self._semantic_scores(rows, str(query), lexical)
        ranked = []
        lexical_max = max(lexical.values(), default=1.0)
        for row in rows:
            source_id = row["id"]
            lexical_score = lexical.get(source_id, 0.0)
            similarity = semantic.get(source_id)
            semantic_match = similarity is not None and similarity >= _SEMANTIC_MIN
            if not lexical_score and not semantic_match:
                continue
            if semantic:
                # Normalize the different score ranges for hybrid retrieval.
                strength = max(0.0, (similarity - _SEMANTIC_MIN) / (1 - _SEMANTIC_MIN)) if similarity is not None else 0.0
                row["score"] = round(0.58 * (lexical_score / lexical_max) + 0.42 * strength, 6)
                row["semantic_score"] = round(similarity, 4) if similarity is not None else None
                row["lexical_score"] = round(lexical_score / lexical_max, 6)
                row["retrieval"] = "hybrid" if lexical_score and semantic_match else "semantic" if semantic_match else "lexical"
            else:
                row["score"] = round(lexical_score / lexical_max, 6)
                row["lexical_score"] = row["score"]
                row["semantic_score"] = None
                row["retrieval"] = "lexical"
            ranked.append(row)
        # Stable tie-breaking: newer snapshots/experiences before older ones
        # at equal relevance; never select a source based on hash age.
        ranked.sort(key=lambda row: row["id"])
        ranked.sort(key=lambda row: row["date"] or "", reverse=True)
        ranked.sort(key=lambda row: (-row["score"], row["kind"] != "official", row["country"] == "general"))
        return ranked[:limit]

    def stats(self):
        with self._connect() as conn:
            by_kind = {row[0]: row[1] for row in conn.execute("SELECT kind, COUNT(*) FROM sources GROUP BY kind")}
            by_country = {row[0]: row[1] for row in conn.execute("SELECT country, COUNT(*) FROM sources GROUP BY country")}
            scope = " WHERE verification='unverified_portal'" if self._external else ""
            eligible = conn.execute("SELECT COUNT(*) FROM sources" + scope).fetchone()[0]
            cached = conn.execute("SELECT COUNT(*) FROM source_embeddings e JOIN sources s ON e.source_id=s.id WHERE e.model_key=?" +
                                  (" AND s.verification='unverified_portal'" if self._external else ""), (self._embedding_key,)).fetchone()[0]
        return {"total": sum(by_kind.values()), "official": by_kind.get("official", 0),
                "community": by_kind.get("community", 0), "by_country": by_country,
                "semantic": {"provider": self._provider, "status": self._embedding_status,
                             "indexed": cached, "total": eligible,
                             "scope": "public-seeds-only" if self._external else "local-all" if self._provider != "off" else "none",
                             "max_new_per_search": self._embedding_max_new}}
