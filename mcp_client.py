"""Optional MCP stdio bridge with a reusable, bounded session per database.

The SDK's async session and stdio contexts belong to one background event-loop
task. Synchronous HTTP/Telegram request threads enqueue work and wait only up to
their own deadline; no process or event loop is created for each lookup.
"""
import atexit
import asyncio
import importlib.util
import json
import logging
import math
import os
import sys
import threading
import time
from collections import deque
from concurrent.futures import Future
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

_LOG = logging.getLogger(__name__)
_MAX_TIMEOUT = 25.0
_IDLE_TIMEOUT = 120.0
_CLOSE_TIMEOUT = 5.0
_MAX_PENDING = 8
_MAX_WORKERS = 4


def _decode_search_result(result):
    if getattr(result, "is_error", False) or getattr(result, "isError", False):
        raise RuntimeError("MCP search failed")
    structured = getattr(result, "structured_content", None)
    if structured is None:
        structured = getattr(result, "structuredContent", None)
    if structured is not None:
        if isinstance(structured, dict) and isinstance(structured.get("result"), list):
            records = structured["result"]
        elif isinstance(structured, list):
            records = structured
        else:
            raise RuntimeError("Invalid MCP structured result")
    else:
        records = []
        for block in result.content:
            if getattr(block, "type", None) != "text":
                raise RuntimeError("Invalid MCP result type")
            obj = json.loads(block.text)
            if isinstance(obj, list):
                records.extend(obj)
            elif isinstance(obj, dict):
                if isinstance(obj.get("result"), list):
                    records.extend(obj["result"])
                else:
                    records.append(obj)
            else:
                raise RuntimeError("Invalid MCP response")
    if not isinstance(records, list) or any(
        not isinstance(row, dict) or not isinstance(row.get("text"), str)
        or row.get("kind") not in {"official", "community"}
        or not row.get("id") for row in records
    ):
        raise RuntimeError("Invalid MCP source records")
    return records


def _child_env():
    # MCP SDK does not inherit all environment variables by default.
    # Forward only retrieval configuration and the embedding credential when
    # external embeddings have been explicitly enabled.
    keys = ("SCHOLARSHIP_EMBEDDINGS_PROVIDER", "SCHOLARSHIP_EMBEDDINGS_MODEL",
            "SCHOLARSHIP_ALLOW_EXTERNAL_EMBEDDINGS", "SCHOLARSHIP_EMBEDDINGS_MAX_NEW")
    env = {key: os.environ[key] for key in keys if key in os.environ}
    if (env.get("SCHOLARSHIP_EMBEDDINGS_PROVIDER", "").strip().casefold() == "openai"
        and env.get("SCHOLARSHIP_ALLOW_EXTERNAL_EMBEDDINGS", "").strip().casefold() in {"1", "true", "yes", "on"}
        and os.getenv("OPENAI_API_KEY")):
        env["OPENAI_API_KEY"] = os.environ["OPENAI_API_KEY"]
    return env


@asynccontextmanager
async def _open_session(db_path, env):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    command_args = [str(Path(__file__).resolve().with_name("mcp_server.py")),
                    "--db-path", db_path]
    params = StdioServerParameters(command=sys.executable, args=command_args, env=env)
    # SDK/child exception output can contain source text. Keep diagnostics at
    # the bridge (exception class only), not arbitrary subprocess stderr.
    with open(os.devnull, "w", encoding="utf-8") as errlog:
        async with stdio_client(params, errlog=errlog) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                yield session


@dataclass
class _Request:
    arguments: dict
    deadline: float
    future: Future


class _WorkerClosed(RuntimeError):
    pass


def _fail_pending(requests):
    for request in requests:
        if request.future.set_running_or_notify_cancel():
            request.future.set_exception(RuntimeError("MCP bridge closed"))


class _Worker:
    def __init__(self, db_path, env):
        self._db_path = db_path
        self._env = env
        self._lock = threading.Lock()
        self._pending = deque()
        self._closed = False
        self._loop = self._task = self._wake = None
        self._thread = threading.Thread(target=self._run, name="masar-mcp", daemon=True)
        self._thread.start()

    @property
    def closed(self):
        with self._lock:
            return self._closed

    def submit(self, arguments, deadline):
        future = Future()
        with self._lock:
            if self._closed:
                raise _WorkerClosed("MCP bridge closed")
            if len(self._pending) >= _MAX_PENDING:
                raise RuntimeError("MCP queue is full")
            self._pending.append(_Request(arguments, deadline, future))
            if self._loop is not None:
                self._loop.call_soon_threadsafe(self._wake.set)
        return future

    async def _next_request(self):
        while True:
            with self._lock:
                if self._closed:
                    return None
                if self._pending:
                    return self._pending.popleft()
                self._wake.clear()
            try:
                async with asyncio.timeout(_IDLE_TIMEOUT):
                    await self._wake.wait()
            except TimeoutError:
                with self._lock:
                    if not self._pending:
                        self._closed = True
                        return None

    async def _close_connection(self, stack):
        try:
            async with asyncio.timeout(_CLOSE_TIMEOUT):
                await stack.aclose()
        except Exception as exc:
            _LOG.warning("MCP session cleanup failed (%s)", type(exc).__name__)

    async def _serve(self):
        with self._lock:
            self._loop = asyncio.get_running_loop()
            self._task = asyncio.current_task()
            self._wake = asyncio.Event()
        stack, session = AsyncExitStack(), None
        try:
            while (request := await self._next_request()) is not None:
                future = request.future
                if not future.set_running_or_notify_cancel():
                    continue
                remaining = request.deadline - time.monotonic()
                if remaining <= 0:
                    future.set_exception(TimeoutError("MCP search deadline exceeded"))
                    continue
                try:
                    # Same asyncio task enters and exits the SDK contexts.
                    # Deadline includes any queue wait and process initialization.
                    async with asyncio.timeout(remaining):
                        if session is None:
                            session = await stack.enter_async_context(_open_session(self._db_path, self._env))
                        raw = await session.call_tool("search_knowledge", request.arguments)
                        result = _decode_search_result(raw)
                except asyncio.CancelledError:
                    future.set_exception(RuntimeError("MCP bridge closed"))
                    raise
                except Exception as exc:
                    _LOG.warning("MCP lookup failed (%s)", type(exc).__name__)
                    if isinstance(exc, TimeoutError):
                        future.set_exception(TimeoutError("MCP search deadline exceeded"))
                    else:
                        future.set_exception(RuntimeError("MCP search failed"))
                    # A failed transport/session is never reused. Do not retry
                    # the same timed-out request; caller can fall back locally.
                    # The next request opens and initializes a fresh session.
                    await self._close_connection(stack)
                    stack, session = AsyncExitStack(), None
                else:
                    future.set_result(result)
        finally:
            await self._close_connection(stack)

    def _run(self):
        try:
            asyncio.run(self._serve())
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            _LOG.warning("MCP worker unavailable (%s)", type(exc).__name__)
        finally:
            with self._lock:
                self._closed = True
                self._loop = self._task = self._wake = None
                pending = list(self._pending)
                self._pending.clear()
            _fail_pending(pending)

    def close(self):
        with self._lock:
            self._closed = True
            pending = list(self._pending)
            self._pending.clear()
            if self._loop is not None and not self._task.done():
                try:
                    self._loop.call_soon_threadsafe(self._task.cancel)
                except RuntimeError:
                    pass  # The event loop is already shutting down.
        _fail_pending(pending)
        self._thread.join(timeout=_CLOSE_TIMEOUT + 1)


_WORKERS = {}
_WORKERS_LOCK = threading.Lock()


def close_mcp_clients():
    """Close idle/in-flight sessions during shutdown; next use opens anew."""
    with _WORKERS_LOCK:
        workers = list(_WORKERS.values())
        _WORKERS.clear()
    for worker in workers:
        worker.close()


atexit.register(close_mcp_clients)


def search_via_mcp(query, country=None, kind=None, limit=6, db_path=None, *, timeout=_MAX_TIMEOUT):
    # Check the optional SDK before opening an asyncio event loop; Windows can
    # prohibit the local event-loop sockets even when stdio is the transport.
    if importlib.util.find_spec('mcp') is None:
        raise RuntimeError('Optional MCP SDK is not installed')
    timeout = float(timeout)
    if not math.isfinite(timeout) or timeout <= 0:
        raise TimeoutError("MCP search deadline exceeded")
    deadline = time.monotonic() + min(timeout, _MAX_TIMEOUT)
    args = {"query": query, "limit": limit}
    if country is not None:
        args["country"] = country
    if kind is not None:
        args["kind"] = kind
    # Database path comes from KnowledgeBase, never a model/HTTP parameter.
    path = str(Path(db_path if db_path is not None else Path(__file__).resolve().parent /
                    "data" / "knowledge.sqlite3").resolve())
    env = _child_env()
    key = (path, tuple(sorted(env.items())))
    # Retry only enqueue against an idle-expired worker, not a completed or
    # ambiguous request. The registry is bounded even with multiple DB paths.
    for _ in range(2):
        with _WORKERS_LOCK:
            for existing_key in list(_WORKERS):
                if _WORKERS[existing_key].closed:
                    del _WORKERS[existing_key]
            worker = _WORKERS.get(key)
            if worker is None:
                if len(_WORKERS) >= _MAX_WORKERS:
                    raise RuntimeError("MCP session capacity reached")
                worker = _WORKERS[key] = _Worker(path, env)
            try:
                future = worker.submit(args, deadline)
                break
            except _WorkerClosed:
                continue
    else:
        raise RuntimeError("MCP worker unavailable")
    try:
        return future.result(timeout=max(0, deadline - time.monotonic()))
    except TimeoutError:
        # Cancel work still queued. Running work has its own same deadline.
        future.cancel()
        raise TimeoutError("MCP search deadline exceeded") from None

