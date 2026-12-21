import os
import json
import threading
import time
import unittest
from unittest.mock import patch
from agent import ScholarshipAgent, country_from, safe_portal, MAX_QUESTION


def selected_quotes(rows):
    return json.dumps({"claims": [{"citation": row["citation"], "quote": row["text"]} for row in rows]}, ensure_ascii=False)

class FakeKnowledge:
    def __init__(self):
        self.calls = []
    def search(self, query, country=None, kind=None, limit=6):
        self.calls.append((query, country, kind))
        return [dict(id=kind, title="مثال", country=country, kind=kind,
                     text="رسالة تجريبية test@example.com +963 999 123 456", url=None, date=None)]

class Tests(unittest.TestCase):
    @patch.dict(os.environ, {"LLM_PROVIDER":"openai", "OPENAI_MODEL":"gpt-4o-mini", "OPENAI_API_KEY":"", "TAVILY_API_KEY":"", "USE_MCP":""})
    def test_offline_labels_privacy(self):
        kb = FakeKnowledge()
        result = ScholarshipAgent(kb).answer("شو منح إيطاليا؟")
        self.assertEqual(result["mode"], "offline")
        self.assertEqual([s["citation"] for s in result["sources"]], ["S1","S2"])
        self.assertIn("غير مؤكدة", result["answer"])
        self.assertNotIn("test@example.com", str(result))
        self.assertNotIn("999 123 456", str(result))
        self.assertTrue(all(c[1]=="italy" for c in kb.calls))
    @patch.dict(os.environ, {"LLM_PROVIDER":"openai", "OPENAI_MODEL":"gpt-4o-mini", "OPENAI_API_KEY":"", "TAVILY_API_KEY":"", "USE_MCP":""})
    def test_context(self):
        kb=FakeKnowledge()
        ScholarshipAgent(kb).answer("وشو الأوراق؟", history=[{"role":"user","content":"منح هنغاريا للماجستير"}])
        self.assertIn("هنغاريا", kb.calls[0][0])
        self.assertEqual(kb.calls[0][1], "hungary")
    @patch.dict(os.environ, {"LLM_PROVIDER":"openai", "OPENAI_MODEL":"gpt-4o-mini", "OPENAI_API_KEY":"test", "TAVILY_API_KEY":"", "USE_MCP":""})
    def test_bad_citations(self):
        with patch.object(ScholarshipAgent, "_run_langchain", return_value="منحة وهمية [S99]"):
            r=ScholarshipAgent(FakeKnowledge()).answer("منح إيطاليا")
        self.assertEqual(r["mode"], "offline")
        self.assertNotIn("وهمية", r["answer"])
    @patch.dict(os.environ, {"LLM_PROVIDER":"openai", "OPENAI_MODEL":"gpt-4o-mini", "OPENAI_API_KEY":"test", "TAVILY_API_KEY":"", "USE_MCP":""})
    def test_valid_citations(self):
        def model(question, country, history, lookup, web, state):
            return selected_quotes(lookup(question, "official"))
        with patch.object(ScholarshipAgent, "_run_langchain", side_effect=model):
            r=ScholarshipAgent(FakeKnowledge()).answer("منح إيطاليا")
        self.assertEqual(r["mode"], "agent")
        self.assertIn("رسالة تجريبية", r["answer"])
        self.assertIn("غير متحقق", r["answer"])
    def test_portals(self):
        self.assertTrue(safe_portal("https://studyinitaly.esteri.it/page", ["esteri.it"]))
        self.assertFalse(safe_portal("https://esteri.it.evil.example", ["esteri.it"]))
        self.assertFalse(safe_portal("http://esteri.it", ["esteri.it"]))
        self.assertEqual(country_from("منح بريطانيا"), "uk")
        self.assertEqual(country_from("منح بإيطاليا"), "italy")
        self.assertIsNone(country_from("إيطاليا بريطانيا"))
    def test_empty(self):
        with self.assertRaises(ValueError):
            ScholarshipAgent(FakeKnowledge()).answer("")


class ExtendedTests(unittest.TestCase):
    @patch.dict(os.environ, {"LLM_PROVIDER":"openai", "OPENAI_MODEL":"gpt-4o-mini", "OPENAI_API_KEY":"synthetic-openai-key", "TAVILY_API_KEY":"", "USE_MCP":""}, clear=True)
    def test_real_agent_code_with_mocked_langchain_tool_loop(self):
        self._assert_mocked_tool_loop({"model":"gpt-4o-mini", "api_key":"synthetic-openai-key"})

    @patch.dict(os.environ, {"LLM_PROVIDER":"zai", "ZAI_MODEL":"glm-5.3-flash", "ZAI_API_KEY":"synthetic-zai-key", "ZAI_BASE_URL":"https://api.z.ai/api/paas/v4", "TAVILY_API_KEY":"", "USE_MCP":""}, clear=True)
    def test_real_zai_agent_without_openai_key(self):
        self._assert_mocked_tool_loop({"model":"glm-5.3-flash", "api_key":"synthetic-zai-key", "base_url":"https://api.z.ai/api/paas/v4"})

    def _assert_mocked_tool_loop(self, expected_config):
        """Run the production tool construction and closure code, without API calls."""
        import sys
        import types
        from concurrent.futures import ThreadPoolExecutor
        kb = FakeKnowledge()
        modules = {name: types.ModuleType(name) for name in
                   ("langchain", "langchain.agents", "langchain.agents.middleware", "langchain_core", "langchain_core.tools", "langchain_openai")}
        modules["langchain_core.tools"].tool = lambda fn: fn
        modules["langchain.agents.middleware"].wrap_model_call = lambda fn: fn
        def model(**kwargs):
            for key, value in expected_config.items():
                self.assertEqual(kwargs[key], value)
            if "base_url" not in expected_config:
                self.assertNotIn("base_url", kwargs)
            self.assertEqual(kwargs["max_retries"], 0)
            self.assertEqual(kwargs["max_tokens"], 1600)
            self.assertLessEqual(kwargs["timeout"], 12)
            return object()
        modules["langchain_openai"].ChatOpenAI = model
        def create_agent(model, tools, system_prompt, middleware):
            self.assertEqual(len(tools), 3)
            self.assertIn("verification", system_prompt)
            class Loop:
                def invoke(self, payload, config):
                    self_payload = payload["messages"]
                    assert self_payload[-1]["role"] == "user"
                    assert config["recursion_limit"] == 12
                    middleware[0](None, lambda _: types.SimpleNamespace(result=[types.SimpleNamespace(
                        usage_metadata={"input_tokens": 12, "output_tokens": 5})]))
                    # LangGraph runs independent tool calls concurrently.
                    with ThreadPoolExecutor(max_workers=8) as pool:
                        results = list(pool.map(lambda i: tools[i % 2](f"منحة {i}"), range(8)))
                    import json
                    parsed = [json.loads(result) for result in results]
                    errors = [r for r in parsed if isinstance(r, dict) and "error" in r]
                    assert len(errors) == 2, parsed
                    rows = {r["citation"]: r for batch in parsed if isinstance(batch, list) for r in batch}
                    return {"messages": [types.SimpleNamespace(content=selected_quotes(list(rows.values())))]}
            return Loop()
        modules["langchain.agents"].create_agent = create_agent
        with patch.dict(sys.modules, modules):
            with self.assertLogs("agent", level="INFO") as logs:
                r = ScholarshipAgent(kb).answer("منح إيطاليا")
        self.assertIn("input_tokens=12 output_tokens=5", " ".join(logs.output))
        self.assertNotIn("منح إيطاليا", " ".join(logs.output))
        self.assertEqual(r["mode"], "agent")
        self.assertEqual(len(kb.calls), 6)
        self.assertEqual({x["citation"] for x in r["sources"]}, {"S1", "S2"})
        self.assertEqual(len(r["sources"]), 2)

    @patch.dict(os.environ, {"LLM_PROVIDER":"zai", "ZAI_MODEL":"glm-5.3-flash", "ZAI_API_KEY":"", "OPENAI_API_KEY":"synthetic-openai-key", "TAVILY_API_KEY":"", "USE_MCP":""}, clear=True)
    def test_missing_zai_key_does_not_fall_back_to_openai(self):
        with patch.object(ScholarshipAgent, "_run_langchain") as model:
            r = ScholarshipAgent(FakeKnowledge()).answer("Italy scholarships")
        model.assert_not_called()
        self.assertEqual(r["mode"], "offline")

    @patch.dict(os.environ, {"LLM_PROVIDER":"openai", "OPENAI_API_KEY":"", "ZAI_API_KEY":"synthetic-zai-key", "ZAI_MODEL":"glm-5.3-flash", "TAVILY_API_KEY":"", "USE_MCP":""}, clear=True)
    def test_missing_openai_key_does_not_fall_back_to_zai(self):
        with patch.object(ScholarshipAgent, "_run_langchain") as model:
            r = ScholarshipAgent(FakeKnowledge()).answer("Italy scholarships")
        model.assert_not_called()
        self.assertEqual(r["mode"], "offline")

    @patch.dict(os.environ, {"LLM_PROVIDER":"openai", "OPENAI_MODEL":"gpt-4o-mini", "OPENAI_API_KEY":"test", "TAVILY_API_KEY":"", "USE_MCP":""})
    def test_unknown_additional_id_and_url_fail_closed(self):
        def fake(question, country, history, lookup, web, state):
            row = lookup(question, "official")[0]
            return json.dumps({"claims": [{"citation": row["citation"], "quote": row["text"]},
                                           {"citation":"S99", "quote":"https://example.invalid"}]})
        with patch.object(ScholarshipAgent, "_run_langchain", side_effect=fake):
            r=ScholarshipAgent(FakeKnowledge()).answer("منح إيطاليا")
        self.assertEqual(r["mode"], "offline")
        self.assertNotIn("example.invalid", r["answer"])
        self.assertNotIn("S99", r["answer"])

    @patch.dict(os.environ, {"LLM_PROVIDER":"openai", "OPENAI_MODEL":"gpt-4o-mini", "OPENAI_API_KEY":"test", "TAVILY_API_KEY":"", "USE_MCP":""})
    def test_only_cited_sources_returned(self):
        def fake(question, country, history, lookup, web, state):
            lookup(question, "official")
            return selected_quotes(lookup(question, "community"))
        with patch.object(ScholarshipAgent, "_run_langchain", side_effect=fake):
            r=ScholarshipAgent(FakeKnowledge()).answer("منح إيطاليا")
        self.assertEqual(r["mode"], "agent")
        self.assertEqual([s["citation"] for s in r["sources"]], ["S2"])

    @patch.dict(os.environ, {"LLM_PROVIDER":"openai", "OPENAI_MODEL":"gpt-4o-mini", "OPENAI_API_KEY":"", "TAVILY_API_KEY":"", "USE_MCP":"1"})
    def test_mcp_failure_only_attempted_once(self):
        kb=FakeKnowledge()
        with patch("mcp_client.search_via_mcp", side_effect=ImportError) as m:
            result=ScholarshipAgent(kb).answer("منح إيطاليا")
        self.assertEqual(m.call_count, 1)
        self.assertEqual(len(kb.calls), 2)
        self.assertIn("unavailable", [s["status"] for s in result["steps"] if s["tool"]=="mcp_search"])

    @patch.dict(os.environ, {"LLM_PROVIDER":"openai", "OPENAI_MODEL":"gpt-4o-mini", "OPENAI_API_KEY":"", "TAVILY_API_KEY":"", "USE_MCP":"1"})
    def test_mcp_returns_same_source_schema(self):
        kb=FakeKnowledge()
        kb.db_path="test-db.sqlite3"
        def search(query, country, kind, limit, db_path, timeout):
            self.assertEqual(db_path, kb.db_path)
            self.assertGreater(timeout, 0)
            self.assertLessEqual(timeout, 8)
            return [{"id":kind, "kind":kind, "country":country, "text":"نتيجة", "title":"مصدر"}]
        with patch("mcp_client.search_via_mcp", side_effect=search):
            r=ScholarshipAgent(kb).answer("منح إيطاليا")
        self.assertFalse(kb.calls)
        self.assertEqual(len(r["sources"]),2)

    @patch.dict(os.environ, {"LLM_PROVIDER":"openai", "OPENAI_MODEL":"gpt-4o-mini", "OPENAI_API_KEY":"test", "TAVILY_API_KEY":"test", "USE_MCP":""})
    def test_web_does_not_forward_model_generated_query(self):
        def fake(question, country, history, lookup, web, state):
            web("private student chat content")
            web("second web search with private text")
            return "invalid citation [S99]"
        with patch.object(ScholarshipAgent, "_run_langchain", side_effect=fake), \
             patch.object(ScholarshipAgent, "_search_web", return_value=[]) as search:
            ScholarshipAgent(FakeKnowledge()).answer("منح إيطاليا user@example.com")
        self.assertEqual(search.call_count, 1)
        sent_query=search.call_args.args[0]
        self.assertNotIn("private", sent_query)
        self.assertNotIn("user@example.com", sent_query)
        self.assertIn("إيطاليا", sent_query)

    def test_date_is_not_personally_identifying_phone(self):
        from agent import redact
        self.assertIn("2026-12-20", redact("تاريخ 2026-12-20"))

    @patch.dict(os.environ, {"LLM_PROVIDER":"openai", "OPENAI_MODEL":"gpt-4o-mini", "OPENAI_API_KEY":"test", "TAVILY_API_KEY":"", "USE_MCP":""})
    def test_known_citation_does_not_validate_invented_claim(self):
        def fake(question, country, history, lookup, web, state):
            row = lookup(question, "official")[0]
            return json.dumps({"claims":[{"citation": row["citation"], "quote": "المنحة مضمونة لجميع الطلاب في 2027."}]})
        with patch.object(ScholarshipAgent, "_run_langchain", side_effect=fake):
            r = ScholarshipAgent(FakeKnowledge()).answer("منح إيطاليا")
        self.assertEqual(r["mode"], "offline")
        self.assertNotIn("مضمونة", r["answer"])

    @patch.dict(os.environ, {"LLM_PROVIDER":"openai", "OPENAI_MODEL":"gpt-4o-mini", "OPENAI_API_KEY":"test", "TAVILY_API_KEY":"", "USE_MCP":""})
    def test_quote_cannot_omit_negation_mid_sentence(self):
        class KB(FakeKnowledge):
            def search(self, *args, **kwargs):
                rows = super().search(*args, **kwargs)
                rows[0]["text"] = "المنحة لا تضمن القبول لكل الطلاب."
                return rows
        def fake(question, country, history, lookup, web, state):
            row = lookup(question, "official")[0]
            return json.dumps({"claims":[{"citation": row["citation"], "quote": "تضمن القبول لكل الطلاب."}]})
        with patch.object(ScholarshipAgent, "_run_langchain", side_effect=fake):
            r = ScholarshipAgent(KB()).answer("منح إيطاليا")
        self.assertEqual(r["mode"], "offline")
        self.assertIn("لا تضمن", r["answer"])

    @patch.dict(os.environ, {"LLM_PROVIDER":"openai", "OPENAI_MODEL":"gpt-4o-mini", "OPENAI_API_KEY":"", "TAVILY_API_KEY":"", "USE_MCP":""})
    def test_explicit_new_country_and_comparison(self):
        history = [{"role":"user", "content":"منح إيطاليا للماجستير"}]
        kb = FakeKnowledge()
        ScholarshipAgent(kb).answer("شو منح هنغاريا؟", country="italy", history=history)
        self.assertEqual({c[1] for c in kb.calls}, {"hungary"})
        self.assertNotIn("إيطاليا", kb.calls[0][0])
        kb = FakeKnowledge()
        result = ScholarshipAgent(kb).answer("قارن إيطاليا وهنغاريا", country="italy", history=history)
        self.assertEqual({c[1] for c in kb.calls}, {"italy", "hungary"})
        self.assertEqual({s["country"] for s in result["sources"]}, {"italy", "hungary"})

    @patch.dict(os.environ, {"LLM_PROVIDER":"openai", "OPENAI_MODEL":"gpt-4o-mini", "OPENAI_API_KEY":"test", "TAVILY_API_KEY":"", "USE_MCP":""})
    def test_long_question_suffix_reaches_model_and_search(self):
        kb = FakeKnowledge()
        tail = " important final question"
        question = "x" * (MAX_QUESTION - len(tail)) + tail
        def fake(q, country, history, lookup, web, state):
            self.assertEqual(q, question)
            lookup(q, "official")
            return '{"claims":[]}'
        with patch.object(ScholarshipAgent, "_run_langchain", side_effect=fake) as model:
            ScholarshipAgent(kb).answer(question)
        self.assertEqual(model.call_args.args[0], question)
        self.assertTrue(all(c[0].endswith(tail) for c in kb.calls))
        with self.assertRaises(ValueError):
            ScholarshipAgent(kb).answer(question + "!")

    @patch.dict(os.environ, {"LLM_PROVIDER":"openai", "OPENAI_MODEL":"gpt-4o-mini", "OPENAI_API_KEY":"", "TAVILY_API_KEY":"test", "USE_MCP":""})
    def test_live_excerpt_visible_despite_local_results(self):
        class ManyRecords(FakeKnowledge):
            def search(self, query, country=None, kind=None, limit=6):
                return [dict(id=f"{kind}{i}", kind=kind, country=country, text=f"Local record {i}", title="Local") for i in range(5)]
        live = {"id":"live", "kind":"official", "country":"italy", "title":"Recent excerpt", "text":"Current portal excerpt", "verification":"live_search_excerpt", "retrieved_at":"2026-12-20"}
        with patch.object(ScholarshipAgent, "_search_web", return_value=[live]):
            r = ScholarshipAgent(ManyRecords()).answer("منح إيطاليا")
        self.assertEqual(r["sources"][0]["id"], "live")
        self.assertIn("Current portal excerpt", r["answer"])

    @patch.dict(os.environ, {"LLM_PROVIDER":"openai", "OPENAI_MODEL":"gpt-4o-mini", "OPENAI_API_KEY":"", "TAVILY_API_KEY":"", "USE_MCP":""})
    def test_request_deadline_returns_without_waiting_for_slow_provider(self):
        release = threading.Event()
        complete = threading.Event()
        class SlowKB(FakeKnowledge):
            def search(self, *args, **kwargs):
                try:
                    release.wait(1)
                    return super().search(*args, **kwargs)
                finally:
                    complete.set()
        try:
            with patch("agent.MAX_REQUEST_SECONDS", 0.06):
                started = time.monotonic()
                r = ScholarshipAgent(SlowKB()).answer("منح إيطاليا")
                self.assertLess(time.monotonic() - started, 0.5)
            self.assertEqual(r["mode"], "offline")
            self.assertIn("مهلة", r["answer"])
        finally:
            release.set()
            complete.wait(2)


if __name__=="__main__":
    unittest.main()
