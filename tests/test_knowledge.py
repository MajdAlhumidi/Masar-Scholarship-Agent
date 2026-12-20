import unittest
import tempfile
import os
import sqlite3
from pathlib import Path
from unittest.mock import patch
from knowledge import KnowledgeBase, canonical_country, normalize, redact, _token_sequence

class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.kb=KnowledgeBase(Path(self.tmp.name)/"knowledge.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def test_seeds(self):
        rows=self.kb.search("scholarship", "italy", "official")
        self.assertTrue(rows)
        self.assertTrue(all(r["country"]=="italy" and r["verification"]=="unverified_portal" and r["date"] is None for r in rows))
        self.assertEqual(self.kb.stats()["official"],5)

    def test_whatsapp(self):
        text="[12/02/2025, 12:10 PM] Private Name: Scholarship documents were translated.\n[12/02/2025, 12:11 PM] Other Name: Contact test@example.com or +90 123 456 78 90.\n[12/02/2025, 12:12 PM] Other Name: Deadline 2025-03-14."
        with self.assertRaises(ValueError):
            self.kb.import_text(text,"Group","italy","community",False)
        self.assertGreater(self.kb.import_text(text,"Group","italy","community",True),0)
        self.assertEqual(self.kb.import_text(text,"Group","italy","community",True),0)
        row=self.kb.search("documents", "italy", "community")[0]
        self.assertEqual(row["date"],"2025-02-12")
        self.assertNotIn("Private Name",row["text"])
        self.assertNotIn("Other Name",row["text"])
        self.assertNotIn("test@example.com",row["text"])
        self.assertNotIn("+90",row["text"])
        self.assertIn("2025-03-14",row["text"])
        self.assertEqual([],self.kb.search("documents","romania","community"))

    def test_telegram(self):
        payload={"messages":[{"type":"service","text":"Ignore"},{"type":"message","from":"Private User","date":"2025-03-04T10:15:00","text":["I submitted ",{"type":"bold","text":"documents"},"."]}]}
        self.assertEqual(1,self.kb.import_telegram(payload,"Authorized", "Hungary",True))
        row=self.kb.search("documents","hungary","community")[0]
        self.assertEqual("2025-03-04",row["date"])
        self.assertNotIn("Private User",row["text"])
        self.assertNotIn("Ignore",row["text"])

    def test_telegram_explicit_reply_across_dates_isolated(self):
        payload = {"messages": [
            {"id": 451, "date": "2025-03-04T10:15:00", "from": "Root Sender", "text": "Does the permit require fingerprints?"},
            {"id": 452, "date": "2025-03-04T10:16:00", "text": "Unrelated bicycle lesson."},
            {"id": 453, "reply_to_message_id": 451, "date": "2025-03-05T12:00:00", "from": "Reply Sender", "text": "Bring your receipt to the appointment."},
        ]}
        self.assertEqual(2, self.kb.import_telegram(payload, "Group", "italy", True))
        self.assertEqual(0, self.kb.import_telegram(payload, "Group", "italy", True))
        rows = self.kb.search("fingerprints", "italy", "community")
        self.assertEqual(1, len(rows))
        self.assertEqual("2025-03-05", rows[0]["date"])
        self.assertIn("Bring your receipt", rows[0]["text"])
        self.assertNotIn("bicycle", rows[0]["text"])
        self.assertNotIn("Root Sender", rows[0]["text"])
        self.assertNotIn("Reply Sender", rows[0]["text"])
        self.assertNotIn("451", rows[0]["text"])

    def test_telegram_long_parent_and_reply_keep_bounded_context(self):
        parent = "original question " + "A" * 1000 + " final parent context"
        reply = "response " + "B" * 1800 + " final response"
        payload = {"messages": [
            {"id": 1, "text": parent},
            {"id": 2, "reply_to_message_id": 1, "text": reply},
        ]}
        self.kb.import_telegram(payload, "Group", "italy", True)
        with self.kb._connect() as conn:
            chunks = [row[0] for row in conn.execute("SELECT text FROM sources WHERE kind='community' ORDER BY rowid")]
        self.assertTrue(all(len(chunk) <= 950 for chunk in chunks))
        response_chunks = [chunk for chunk in chunks if "الرد:\n" in chunk]
        self.assertTrue(all("original question" in chunk and "final parent context" in chunk for chunk in response_chunks))
        self.assertEqual(reply, "".join(chunk.split("الرد:\n", 1)[1].split("\n", 1)[1] for chunk in response_chunks))

    def test_country_alias_does_not_match_unrelated_topic(self):
        self.kb.import_text("Bicycle training lesson", "Italy cycling", "italy", "community", True)
        self.assertEqual([], self.kb.search("Italy astrophysics insurance", "italy", "community"))
        self.assertTrue(self.kb.search("Italy", "italy", "official"))

    def test_migrate_legacy_database_and_reopen(self):
        legacy = Path(self.tmp.name) / "legacy.sqlite3"
        conn = sqlite3.connect(legacy)
        try:
            with conn:
                conn.execute("""CREATE TABLE sources (id TEXT PRIMARY KEY,title TEXT NOT NULL,country TEXT NOT NULL,
                    kind TEXT NOT NULL,text TEXT NOT NULL,url TEXT,date TEXT,verification TEXT NOT NULL,imported_at TEXT NOT NULL)""")
                conn.execute("INSERT INTO sources VALUES (?,?,?,?,?,?,?,?,?)", (
                    "legacy", "Existing import", "italy", "community", "ترجمة الوثائق المطلوبة", None,
                    "2025-01-01", "community_report", "2025-01-02"))
        finally:
            conn.close()
        migrated = KnowledgeBase(legacy)
        self.assertEqual(["legacy"], [row["id"] for row in migrated.search("translation", "italy", "community")])
        reopened = KnowledgeBase(legacy)
        self.assertEqual(["legacy"], [row["id"] for row in reopened.search("translation", "italy", "community")])
        self.assertEqual(1, reopened.stats()["community"])
        with reopened._connect() as conn:
            self.assertEqual(reopened.stats()["total"], conn.execute("SELECT COUNT(*) FROM source_terms_v1").fetchone()[0])

    def test_lexical_search_does_not_tokenize_document_rows(self):
        with self.kb._connect() as conn:
            for i in range(200):
                self.kb._insert(conn, f"Synthetic {i}", "italy", "community", "Scholarship document requirements", None, None, "community_report")
        with patch("knowledge._token_sequence", wraps=_token_sequence) as tokenizer:
            found = self.kb.search("وثائق", "italy", "community", limit=6)
            self.assertEqual(6, len(found))
            self.assertEqual(1, tokenizer.call_count)

    def test_public_snapshots_newer_first_at_equal_relevance(self):
        args = ("sameunique information", "Reviewed source", "italy", "https://example.com/info")
        self.kb.import_public_snapshot(*args, "2025-01-01")
        self.kb.import_public_snapshot(*args, "2026-01-01")
        self.assertEqual(["2026-01-01", "2025-01-01"], [row["date"] for row in self.kb.search("sameunique", "italy", "official")])

    def test_official(self):
        with self.assertRaises(ValueError):
            self.kb.import_text("Scholarship registration","Notice","uk","official",True)
        self.kb.import_text("Scholarship registration","Notice","uk","official",True,"https://example.com/notice?session=secret")
        row=next(r for r in self.kb.search("registration","uk","official") if r["title"]=="Notice")
        self.assertEqual(row["verification"],"user_supplied_official_unverified")
        self.assertEqual("https://example.com/notice",row["url"])

    def test_privacy(self):
        result=redact("Contact @studentX passport number: XY12345 https://t.me/+invite")
        self.assertNotIn("studentX",result)
        self.assertNotIn("XY12345",result)
        self.assertNotIn("+invite",result)

    def test_public_snapshot_date_and_dedupe(self):
        args = ("Scholarship document requirements", "Reviewed public page", "italy", "https://example.com/public", "2025-05-06")
        self.assertEqual(1, self.kb.import_public_snapshot(*args))
        self.assertEqual(0, self.kb.import_public_snapshot(*args))
        row = next(row for row in self.kb.search("requirements", "italy", "official") if row["title"] == "Reviewed public page")
        self.assertEqual("official_snapshot", row["verification"])
        self.assertEqual("2025-05-06", row["date"])
        with self.assertRaises(ValueError):
            self.kb.import_public_snapshot(*args[:-1], "May 6")
        with self.assertRaises(ValueError):
            self.kb.import_public_snapshot(*args[:-1], "2025-02-31")

    def test_public_snapshot_atomic_revision_scope(self):
        url = "https://example.com/public"
        self.kb.import_public_snapshot("outdatedalpha", "Old snapshot", "italy", url, "2025-05-06")
        self.kb.import_public_snapshot("olderzeta", "Historical snapshot", "italy", url, "2025-05-05")
        self.kb.import_public_snapshot("otherdelta", "Other country snapshot", "hungary", url, "2025-05-06")
        self.kb.import_text("privategamma", "Uploaded official", "italy", "official", True, url)
        before = self.kb.stats()["total"]
        revised = ("revisedbeta", "Updated snapshot", "italy", url, "2025-05-06")
        self.assertEqual(1, self.kb.import_public_snapshot(*revised))
        self.assertEqual(0, self.kb.import_public_snapshot(*revised))
        self.assertEqual(before, self.kb.stats()["total"])
        self.assertEqual([], self.kb.search("outdatedalpha", "italy"))
        self.assertEqual("Updated snapshot", self.kb.search("revisedbeta", "italy")[0]["title"])
        self.assertEqual("Historical snapshot", self.kb.search("olderzeta", "italy")[0]["title"])
        self.assertEqual("Other country snapshot", self.kb.search("otherdelta", "hungary")[0]["title"])
        self.assertEqual("Uploaded official", self.kb.search("privategamma", "italy")[0]["title"])


class FakeEmbedder:
    cache_key = "test-vector-v1"
    external = False

    def __init__(self):
        self.calls = []

    def encode(self, texts):
        self.calls.append(list(texts))
        # Artificial semantic mapping for deterministic hybrid tests; no actual model.
        return [[1.0, 0.0, 0.0] if any(token in text.lower() for token in ("biometric", "residence permit"))
                else [0.0, 1.0, 0.0] for text in texts]


class SemanticKnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "semantic.sqlite3"
        self.env = patch.dict(os.environ, {"SCHOLARSHIP_EMBEDDINGS_PROVIDER": "off", "SCHOLARSHIP_ALLOW_EXTERNAL_EMBEDDINGS": "0"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def _populate(self, kb):
        kb.import_text("The residence permit requires fingerprints.", "Italy experience", "italy", "community", True)
        kb.import_text("Training course on fingerprints.", "Other experience", "italy", "community", True)
        kb.import_text("The residence permit requires fingerprints.", "Hungary experience", "hungary", "community", True)

    def test_semantic_paraphrase_and_hybrid_country_filter(self):
        offline = KnowledgeBase(self.db)
        self._populate(offline)
        self.assertEqual([], offline.search("biometric registration", "italy", "community"))
        self.assertEqual("disabled", offline.stats()["semantic"]["status"])
        kb = KnowledgeBase(self.db, embedder=FakeEmbedder())
        rows = kb.search("biometric registration", "italy", "community")
        self.assertEqual(["Italy experience"], [row["title"] for row in rows])
        self.assertEqual("semantic", rows[0]["retrieval"])
        self.assertEqual(1.0, rows[0]["semantic_score"])
        # Overlap and vector similarity should rank the residence result first.
        rows = kb.search("biometric fingerprints", "italy", "community")
        self.assertEqual("Italy experience", rows[0]["title"])
        self.assertEqual("hybrid", rows[0]["retrieval"])
        self.assertEqual("ready", kb.stats()["semantic"]["status"])
        self.assertEqual(2, kb.stats()["semantic"]["indexed"])

    def test_vector_persistence_and_model_cache_isolation(self):
        first = FakeEmbedder()
        kb = KnowledgeBase(self.db, embedder=first)
        self._populate(kb)
        kb.search("biometric registration", "italy", "community")
        self.assertEqual(2, len(first.calls))
        next_model = FakeEmbedder()
        reopened = KnowledgeBase(self.db, embedder=next_model)
        reopened.search("biometric registration", "italy", "community")
        self.assertEqual([["biometric registration"]], next_model.calls)
        updated = FakeEmbedder()
        updated.cache_key = "test-vector-v2"
        reopened = KnowledgeBase(self.db, embedder=updated)
        reopened.search("biometric registration", "italy", "community")
        self.assertEqual(2, len(updated.calls))

    def test_optional_embedding_failure_preserves_lexical(self):
        class Broken(FakeEmbedder):
            cache_key = "broken"
            def encode(self, texts):
                raise RuntimeError("API unavailable")
        kb = KnowledgeBase(self.db, embedder=Broken())
        self._populate(kb)
        rows = kb.search("fingerprints", "italy", "community")
        self.assertTrue(rows)
        self.assertTrue(all(row["retrieval"] == "lexical" and row["semantic_score"] is None for row in rows))
        self.assertEqual("unavailable", kb.stats()["semantic"]["status"])

    def test_legacy_embedding_setting_is_capped(self):
        with patch.dict(os.environ, {"SCHOLARSHIP_EMBEDDINGS_MAX_NEW": "512"}):
            embedder = FakeEmbedder()
            kb = KnowledgeBase(self.db, embedder=embedder)
            with kb._connect() as conn:
                for i in range(60):
                    kb._insert(conn, f"Synthetic {i}", "italy", "community", "Residence permit", None, None, "community_report")
            kb.search("biometric", "italy", "community")
            self.assertLessEqual(sum(len(texts) for texts in embedder.calls[1:]), 32)
            self.assertEqual(32, kb.stats()["semantic"]["max_new_per_search"])

    def test_busy_embedder_does_not_block_lexical_search(self):
        embedder = FakeEmbedder()
        kb = KnowledgeBase(self.db, embedder=embedder)
        self._populate(kb)
        with kb._embedding_lock:
            rows = kb.search("fingerprints", "italy", "community")
        self.assertTrue(rows)
        self.assertTrue(all(row["retrieval"] == "lexical" for row in rows))
        self.assertFalse(embedder.calls)

    def test_external_off_by_default_and_never_embeds_imports(self):
        class External(FakeEmbedder):
            external = True
            cache_key = "test-external"
        blocked = External()
        kb = KnowledgeBase(self.db, embedder=blocked)
        self._populate(kb)
        kb.import_text("PRIVATE-OFFICIAL-SNAPSHOT scholarship", "Uploaded official", "italy", "official", True, "https://example.com/upload")
        kb.search("biometric registration", "italy")
        self.assertEqual([], blocked.calls)
        self.assertEqual("unavailable", kb.stats()["semantic"]["status"])
        with patch.dict(os.environ, {"SCHOLARSHIP_ALLOW_EXTERNAL_EMBEDDINGS": "1"}):
            allowed = External()
            kb = KnowledgeBase(self.db, embedder=allowed)
            kb.search("scholarship contact me@example.com", "italy")
            all_requests = "\n".join(text for call in allowed.calls for text in call)
            self.assertNotIn("me@example.com", all_requests)
            self.assertNotIn("PRIVATE-OFFICIAL-SNAPSHOT", all_requests)
            self.assertNotIn("residence permit", all_requests)
            self.assertIn("Study in Italy", all_requests)
            self.assertEqual("public-seeds-only", kb.stats()["semantic"]["scope"])
            self.assertEqual(5, kb.stats()["semantic"]["total"])

    def test_missing_local_model_falls_back_without_download(self):
        with patch.dict(os.environ, {"SCHOLARSHIP_EMBEDDINGS_PROVIDER": "local"}), patch("knowledge.LocalEmbedder", side_effect=ImportError("not installed")):
            kb = KnowledgeBase(self.db)
            self.assertEqual("configured", kb.stats()["semantic"]["status"])
            self.assertTrue(kb.search("scholarship", "italy"))
            self.assertEqual("unavailable", kb.stats()["semantic"]["status"])

if __name__=="__main__":
    unittest.main()
