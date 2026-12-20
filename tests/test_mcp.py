"""MCP response and stdio transport tests; actual SDK test skips if not installed."""
import importlib.util
import json
import tempfile
import types
import unittest
from pathlib import Path
from mcp_client import _decode_search_result, search_via_mcp
from knowledge import KnowledgeBase

ROW = {"id":"S-example", "text":"Example", "kind":"official", "country":"italy"}

class McpTests(unittest.TestCase):
    def test_structured_response(self):
        result=types.SimpleNamespace(isError=False, structuredContent={"result":[ROW]}, content=[])
        self.assertEqual(_decode_search_result(result), [ROW])
        result=types.SimpleNamespace(is_error=False, structured_content={"result":[]}, content=[])
        self.assertEqual(_decode_search_result(result), [])
    def test_text_only_response(self):
        result=types.SimpleNamespace(isError=False, content=[
            types.SimpleNamespace(type="text", text=json.dumps({"result":[ROW]}))])
        self.assertEqual(_decode_search_result(result), [ROW])
    def test_invalid_and_error_response(self):
        for result in (types.SimpleNamespace(isError=True),
                       types.SimpleNamespace(isError=False, structuredContent={"result":[{"text":"bad"}]})):
            with self.assertRaises(RuntimeError):
                _decode_search_result(result)

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "optional MCP SDK not installed")
    def test_live_stdio_against_isolated_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"isolated.sqlite3"
            kb=KnowledgeBase(path)
            kb.import_text("أوراق المنحة والتصديق تجربة دراسية اختبارية فريدة",
                           "تجربة اختبارية", "italy", "community", True)
            result=search_via_mcp("تصديق منحة تجربة اختبارية", country="italy", kind="community", db_path=path)
            self.assertGreaterEqual(len(result), 1)
            self.assertEqual(result[0]["kind"], "community")
            self.assertIn("اختبارية", result[0]["text"])

if __name__=="__main__":
    unittest.main()

