"""MCP response and stdio transport tests; actual SDK test skips if not installed."""
import importlib.util
import asyncio
import json
import os
import tempfile
import threading
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch
from mcp_client import _Worker, _child_env, _decode_search_result, close_mcp_clients, search_via_mcp
from knowledge import KnowledgeBase

ROW = {"id":"S-example", "text":"Example", "kind":"official", "country":"italy"}

class McpTests(unittest.TestCase):
    def tearDown(self):
        close_mcp_clients()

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

    def test_child_environment_contains_only_retrieval_configuration(self):
        values = {"OPENAI_API_KEY":"example-openai", "TAVILY_API_KEY":"example-tavily",
                  "TELEGRAM_BOT_TOKEN":"example-telegram", "MASAR_ADMIN_TOKEN":"example-admin",
                  "SCHOLARSHIP_EMBEDDINGS_PROVIDER":"openai", "SCHOLARSHIP_ALLOW_EXTERNAL_EMBEDDINGS":"0"}
        with patch.dict(os.environ, values, clear=True):
            self.assertNotIn("OPENAI_API_KEY", _child_env())
            os.environ["SCHOLARSHIP_ALLOW_EXTERNAL_EMBEDDINGS"] = "1"
            env = _child_env()
            self.assertEqual(env["OPENAI_API_KEY"], "example-openai")
            for key in ("TAVILY_API_KEY", "TELEGRAM_BOT_TOKEN", "MASAR_ADMIN_TOKEN"):
                self.assertNotIn(key, env)

    def test_config_loaded_only_explicitly_and_known_keys(self):
        import config
        # Importing/reloading the config module must not open a .env file.
        with patch.object(Path, "read_text", side_effect=AssertionError("unexpected read")):
            importlib.reload(config)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"PORT": "1234"}, clear=True):
            path = Path(tmp)
            (path / ".env").write_text("PORT=9000\nMASAR_ADMIN_TOKEN=example\n"
                                        "TELEGRAM_WORKERS=4\nUNRELATED_KEY=ignored\n", encoding="utf-8")
            with patch.object(config, "ROOT", path):
                config.load_env()
            self.assertEqual(os.environ["PORT"], "1234")
            self.assertEqual(os.environ["MASAR_ADMIN_TOKEN"], "example")
            self.assertEqual(os.environ["TELEGRAM_WORKERS"], "4")
            self.assertNotIn("UNRELATED_KEY", os.environ)

    def test_concurrent_requests_reuse_one_session_and_cleanup(self):
        opened, closed, calls = [], [], []

        class Session:
            async def call_tool(self, name, arguments):
                if name != "search_knowledge":
                    raise AssertionError("Wrong tool name")
                calls.append(arguments["query"])
                await asyncio.sleep(0.01)
                return types.SimpleNamespace(structured_content={"result":[ROW]})

        @asynccontextmanager
        async def opener(db_path, env):
            opened.append(db_path)
            try:
                yield Session()
            finally:
                closed.append(db_path)

        with patch("mcp_client.importlib.util.find_spec", return_value=object()), \
             patch("mcp_client._open_session", opener), tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "isolated.sqlite3"
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda n: search_via_mcp(str(n), db_path=path), range(8)))
            self.assertEqual(results, [[ROW]] * 8)
            self.assertEqual(len(opened), 1)
            self.assertEqual(sorted(calls), [str(n) for n in range(8)])
            close_mcp_clients()
            self.assertEqual(closed, opened)

    def test_failed_session_reconnects_without_repeating_first_lookup(self):
        opened, closed, calls = [], [], []

        @asynccontextmanager
        async def opener(db_path, env):
            generation = len(opened)
            opened.append(generation)

            class Session:
                async def call_tool(self, name, arguments):
                    calls.append(arguments["query"])
                    if generation == 0:
                        raise RuntimeError("internal source details")
                    return types.SimpleNamespace(structured_content={"result":[ROW]})

            try:
                yield Session()
            finally:
                closed.append(generation)

        with patch("mcp_client.importlib.util.find_spec", return_value=object()), \
             patch("mcp_client._open_session", opener), tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "isolated.sqlite3"
            with self.assertRaisesRegex(RuntimeError, "^MCP search failed$"):
                search_via_mcp("first", db_path=path)
            self.assertEqual(search_via_mcp("second", db_path=path), [ROW])
            self.assertEqual(opened, [0, 1])
            self.assertEqual(calls, ["first", "second"])
            close_mcp_clients()
            self.assertEqual(closed, [0, 1])

    def test_queue_deadline_drops_expired_request(self):
        started = threading.Event()
        calls = []

        class Session:
            async def call_tool(self, name, arguments):
                query = arguments["query"]
                calls.append(query)
                if query == "first":
                    started.set()
                    await asyncio.sleep(0.15)
                return types.SimpleNamespace(structured_content={"result":[ROW]})

        @asynccontextmanager
        async def opener(db_path, env):
            yield Session()

        with patch("mcp_client.importlib.util.find_spec", return_value=object()), \
             patch("mcp_client._open_session", opener), tempfile.TemporaryDirectory() as tmp, \
             ThreadPoolExecutor(max_workers=1) as pool:
            path = Path(tmp) / "isolated.sqlite3"
            first = pool.submit(search_via_mcp, "first", db_path=path)
            self.assertTrue(started.wait(2))
            with self.assertRaises(TimeoutError):
                search_via_mcp("expired", db_path=path, timeout=0.02)
            self.assertEqual(first.result(timeout=2), [ROW])
            self.assertEqual(search_via_mcp("next", db_path=path), [ROW])
            self.assertEqual(calls, ["first", "next"])

    def test_active_deadline_closes_and_reconnects(self):
        opened = []

        class Session:
            async def call_tool(self, name, arguments):
                if arguments["query"] == "slow":
                    await asyncio.sleep(5)
                return types.SimpleNamespace(structured_content={"result":[ROW]})

        @asynccontextmanager
        async def opener(db_path, env):
            opened.append(db_path)
            yield Session()

        with patch("mcp_client.importlib.util.find_spec", return_value=object()), \
             patch("mcp_client._open_session", opener), tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "isolated.sqlite3"
            self.assertEqual(search_via_mcp("warmup", db_path=path), [ROW])
            with self.assertRaises(TimeoutError):
                search_via_mcp("slow", db_path=path, timeout=0.1)
            self.assertEqual(search_via_mcp("next", db_path=path), [ROW])
            self.assertEqual(len(opened), 2)

    def test_queue_capacity_and_shutdown_fail_waiters(self):
        import time

        started, closed = threading.Event(), threading.Event()

        class Session:
            async def call_tool(self, name, arguments):
                started.set()
                await asyncio.Event().wait()

        @asynccontextmanager
        async def opener(db_path, env):
            try:
                yield Session()
            finally:
                closed.set()

        with patch("mcp_client._open_session", opener), patch("mcp_client._MAX_PENDING", 1):
            worker = _Worker("mock-database", {})
            try:
                first = worker.submit({"query":"first"}, time.monotonic() + 15)
                self.assertTrue(started.wait(2))
                second = worker.submit({"query":"second"}, time.monotonic() + 15)
                with self.assertRaisesRegex(RuntimeError, "queue is full"):
                    worker.submit({"query":"third"}, time.monotonic() + 15)
                worker.close()
                for future in (first, second):
                    with self.assertRaisesRegex(RuntimeError, "bridge closed"):
                        future.result(timeout=2)
                self.assertTrue(closed.is_set())
            finally:
                worker.close()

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
            self.assertEqual(search_via_mcp("تصديق منحة تجربة اختبارية", country="italy", kind="community", db_path=path), result)
            close_mcp_clients()

if __name__=="__main__":
    unittest.main()

