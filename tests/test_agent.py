import os
import unittest
from unittest.mock import patch
from agent import ScholarshipAgent, country_from, safe_portal

class FakeKnowledge:
    def __init__(self):
        self.calls = []
    def search(self, query, country=None, kind=None, limit=6):
        self.calls.append((query, country, kind))
        return [dict(id=kind, title="مثال", country=country, kind=kind,
                     text="رسالة تجريبية test@example.com +963 999 123 456", url=None, date=None)]

class Tests(unittest.TestCase):
    @patch.dict(os.environ, {"OPENAI_API_KEY":"", "TAVILY_API_KEY":"", "USE_MCP":""})
    def test_offline_labels_privacy(self):
        kb = FakeKnowledge()
        result = ScholarshipAgent(kb).answer("شو منح إيطاليا؟")
        self.assertEqual(result["mode"], "offline")
        self.assertEqual([s["citation"] for s in result["sources"]], ["S1","S2"])
        self.assertIn("غير مؤكدة", result["answer"])
        self.assertNotIn("test@example.com", str(result))
        self.assertNotIn("999 123 456", str(result))
        self.assertTrue(all(c[1]=="italy" for c in kb.calls))
    @patch.dict(os.environ, {"OPENAI_API_KEY":"", "TAVILY_API_KEY":"", "USE_MCP":""})
    def test_context(self):
        kb=FakeKnowledge()
        ScholarshipAgent(kb).answer("وشو الأوراق؟", history=[{"role":"user","content":"منح هنغاريا للماجستير"}])
        self.assertIn("هنغاريا", kb.calls[0][0])
        self.assertEqual(kb.calls[0][1], "hungary")
    @patch.dict(os.environ, {"OPENAI_API_KEY":"test", "TAVILY_API_KEY":"", "USE_MCP":""})
    def test_bad_citations(self):
        with patch.object(ScholarshipAgent, "_run_langchain", return_value="منحة وهمية [S99]"):
            r=ScholarshipAgent(FakeKnowledge()).answer("منح إيطاليا")
        self.assertEqual(r["mode"], "offline")
        self.assertNotIn("وهمية", r["answer"])
    @patch.dict(os.environ, {"OPENAI_API_KEY":"test", "TAVILY_API_KEY":"", "USE_MCP":""})
    def test_valid_citations(self):
        def model(question, country, history, lookup, web):
            lookup(question, "official")
            return "راجع المصدر [S1]"
        with patch.object(ScholarshipAgent, "_run_langchain", side_effect=model):
            r=ScholarshipAgent(FakeKnowledge()).answer("منح إيطاليا")
        self.assertEqual(r["mode"], "agent")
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
    @patch.dict(os.environ, {"OPENAI_API_KEY":"test", "TAVILY_API_KEY":"", "USE_MCP":""})
    def test_real_agent_code_with_mocked_langchain_tool_loop(self):
        """Run the production tool construction and closure code, without API calls."""
        import sys
        import types
        from concurrent.futures import ThreadPoolExecutor
        kb = FakeKnowledge()
        modules = {name: types.ModuleType(name) for name in
                   ("langchain", "langchain.agents", "langchain_core", "langchain_core.tools", "langchain_openai")}
        modules["langchain_core.tools"].tool = lambda fn: fn
        def model(**kwargs):
            self.assertEqual(kwargs["max_retries"], 0)
            return object()
        modules["langchain_openai"].ChatOpenAI = model
        def create_agent(model, tools, system_prompt):
            self.assertEqual(len(tools), 3)
            self.assertIn("verification", system_prompt)
            class Loop:
                def invoke(self, payload, config):
                    self_payload = payload["messages"]
                    assert self_payload[-1]["role"] == "user"
                    assert config["recursion_limit"] == 18
                    # LangGraph runs independent tool calls concurrently.
                    with ThreadPoolExecutor(max_workers=8) as pool:
                        results = list(pool.map(lambda i: tools[i % 2](f"منحة {i}"), range(8)))
                    import json
                    parsed = [json.loads(result) for result in results]
                    errors = [r for r in parsed if isinstance(r, dict) and "error" in r]
                    assert len(errors) == 2, parsed
                    return {"messages": [types.SimpleNamespace(content="راجع [S1] [S2]")]}
            return Loop()
        modules["langchain.agents"].create_agent = create_agent
        with patch.dict(sys.modules, modules):
            r = ScholarshipAgent(kb).answer("منح إيطاليا")
        self.assertEqual(r["mode"], "agent")
        self.assertEqual(len(kb.calls), 6)
        self.assertEqual({x["citation"] for x in r["sources"]}, {"S1", "S2"})
        self.assertEqual(len(r["sources"]), 2)

    @patch.dict(os.environ, {"OPENAI_API_KEY":"test", "TAVILY_API_KEY":"", "USE_MCP":""})
    def test_unknown_additional_id_and_url_fail_closed(self):
        def fake(question, country, history, lookup, web):
            lookup(question, "official")
            return "راجع [S1] و[S99, S2] https://example.invalid"
        with patch.object(ScholarshipAgent, "_run_langchain", side_effect=fake):
            r=ScholarshipAgent(FakeKnowledge()).answer("منح إيطاليا")
        self.assertEqual(r["mode"], "offline")
        self.assertNotIn("example.invalid", r["answer"])
        self.assertNotIn("S99", r["answer"])

    @patch.dict(os.environ, {"OPENAI_API_KEY":"test", "TAVILY_API_KEY":"", "USE_MCP":""})
    def test_only_cited_sources_returned(self):
        def fake(question, country, history, lookup, web):
            lookup(question, "official")
            lookup(question, "community")
            return "راجع [S2]"
        with patch.object(ScholarshipAgent, "_run_langchain", side_effect=fake):
            r=ScholarshipAgent(FakeKnowledge()).answer("منح إيطاليا")
        self.assertEqual(r["mode"], "agent")
        self.assertEqual([s["citation"] for s in r["sources"]], ["S2"])

    @patch.dict(os.environ, {"OPENAI_API_KEY":"", "TAVILY_API_KEY":"", "USE_MCP":"1"})
    def test_mcp_failure_only_attempted_once(self):
        kb=FakeKnowledge()
        with patch("mcp_client.search_via_mcp", side_effect=ImportError) as m:
            result=ScholarshipAgent(kb).answer("منح إيطاليا")
        self.assertEqual(m.call_count, 1)
        self.assertEqual(len(kb.calls), 2)
        self.assertIn("unavailable", [s["status"] for s in result["steps"] if s["tool"]=="mcp_search"])

    @patch.dict(os.environ, {"OPENAI_API_KEY":"", "TAVILY_API_KEY":"", "USE_MCP":"1"})
    def test_mcp_returns_same_source_schema(self):
        kb=FakeKnowledge()
        kb.db_path="test-db.sqlite3"
        def search(query, country, kind, limit, db_path):
            self.assertEqual(db_path, kb.db_path)
            return [{"id":kind, "kind":kind, "country":country, "text":"نتيجة", "title":"مصدر"}]
        with patch("mcp_client.search_via_mcp", side_effect=search):
            r=ScholarshipAgent(kb).answer("منح إيطاليا")
        self.assertFalse(kb.calls)
        self.assertEqual(len(r["sources"]),2)

    @patch.dict(os.environ, {"OPENAI_API_KEY":"test", "TAVILY_API_KEY":"test", "USE_MCP":""})
    def test_web_does_not_forward_model_generated_query(self):
        def fake(question, country, history, lookup, web):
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


if __name__=="__main__":
    unittest.main()
