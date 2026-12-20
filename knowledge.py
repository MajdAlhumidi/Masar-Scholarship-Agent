"""Local scholarship knowledge base and authorized conversation import.

No network dependencies by default. Source types and publication dates are preserved;
the built-in portal directory is not a live verification of scholarship terms.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import threading
import unicodedata
from collections import Counter
from contextlib import contextmanager
from datetime import date as Date, datetime
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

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


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[\w]+", normalize(text), flags=re.UNICODE)
    out = set()
    for word in words:
        if len(word) < 2 or word in _STOP:
            continue
        out.add(_SYNONYMS.get(word, word))
    return out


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
            self._embedding_max_new = min(4096, max(1, int(os.environ.get("SCHOLARSHIP_EMBEDDINGS_MAX_NEW", "512"))))
        except ValueError:
            self._embedding_max_new = 512
        with self._connect() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS sources (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, country TEXT NOT NULL,
                kind TEXT NOT NULL CHECK(kind IN ('official','community')),
                text TEXT NOT NULL, url TEXT, date TEXT, verification TEXT NOT NULL,
                imported_at TEXT NOT NULL)""")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_sources_country_kind ON sources(country,kind)")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_sources_snapshot_identity ON sources(country,url,date) WHERE verification='official_snapshot'")
            conn.execute("""CREATE TABLE IF NOT EXISTS source_embeddings (
                source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
                model_key TEXT NOT NULL, vector TEXT NOT NULL,
                PRIMARY KEY(source_id, model_key))""")
            conn.execute("CREATE INDEX IF NOT EXISTS ix_source_embeddings_model ON source_embeddings(model_key)")
            for title, country, url, text in _SEEDS:
                self._insert(conn, title, country, "official", text, url, None, "unverified_portal")

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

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
        records = []
        for msg in messages:
            if not isinstance(msg, dict) or msg.get("type", "message") != "message":
                continue
            body = redact(_telegram_text(msg.get("text", "")))
            if body:
                records.append((_date(msg.get("date")), body))
        with self._connect() as conn:
            return sum(self._insert(conn, title, country, "community", chunk, url, d, "community_report") for d, chunk in _chunks(records))

    def _get_embedder(self):
        if self._provider == "off" or self._embedding_load_failed:
            return None
        if self._embedder is not None:
            return self._embedder
        try:
            self._embedder = LocalEmbedder(self._model_name) if self._provider == "local" else OpenAIEmbedder(self._model_name)
            return self._embedder
        except Exception:
            # Optional dependency/model/key unavailable. No exception text is
            # exposed, since providers can produce credential-bearing errors.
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
        candidates = [row for row in rows if self._semantic_eligible(row)]
        if not candidates:
            return {}
        with self._embedding_lock:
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
                # Limit cold-start work; prioritize lexical hits, then gradually
                # index remaining sources on later searches; never lose lexical hits.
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
            except Exception:
                # Preserve the offline lexical path even if an optional model,
                # external API, or embedding cache fails during retrieval.
                self._embedding_status = "unavailable"
                return {}

    def search(self, query, country=None, kind=None, limit=6):
        query_terms = _tokens(query)
        if not str(query or "").strip():
            return []
        params = []
        clauses = []
        if country and canonical_country(country) != "general":
            clauses.append("country IN (?, 'general')")
            params.append(canonical_country(country))
        if kind and kind != "all":
            if kind not in {"official", "community"}:
                raise ValueError("Invalid source kind.")
            clauses.append("kind = ?")
            params.append(kind)
        sql = "SELECT * FROM sources" + (" WHERE " + " AND ".join(clauses) if clauses else "")
        with self._connect() as conn:
            rows = [dict(row) for row in conn.execute(sql, params)]
        candidate_terms = []
        doc_frequency: Counter = Counter()
        for row in rows:
            terms = _tokens(row["text"] + " " + row["title"] + " " + " ".join(_COUNTRIES[row["country"]]))
            candidate_terms.append(terms)
            doc_frequency.update(terms & query_terms)
        lexical = {}
        total = len(rows)
        for row, terms in zip(rows, candidate_terms):
            overlap = query_terms & terms
            if not overlap:
                continue
            title_terms = _tokens(row["title"])
            weighted_overlap = sum(1 + math.log((total + 1) / (doc_frequency[t] + 1)) for t in overlap)
            score = weighted_overlap / math.sqrt(len(query_terms)) + 0.25 * len(query_terms & title_terms)
            if country and canonical_country(country) == row["country"]:
                score += 0.1
            lexical[row["id"]] = score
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
                row["score"] = round(0.58 * (lexical_score / lexical_max) + 0.42 * strength, 4)
                row["semantic_score"] = round(similarity, 4) if similarity is not None else None
                row["lexical_score"] = round(lexical_score, 4)
                row["retrieval"] = "hybrid" if lexical_score and semantic_match else "semantic" if semantic_match else "lexical"
            else:
                row["score"] = round(lexical_score, 4)
                row["lexical_score"] = round(lexical_score, 4)
                row["semantic_score"] = None
                row["retrieval"] = "lexical"
            ranked.append(row)
        ranked.sort(key=lambda row: (-row["score"], row["kind"] != "official", row["id"]))
        return ranked[:max(0, min(int(limit), 50))]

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
