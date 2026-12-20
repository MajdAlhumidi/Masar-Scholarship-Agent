"""Optional MCP client bridge; stdio only, same local knowledge database."""
import asyncio
import importlib.util
import json
import os
import sys
from pathlib import Path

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

async def _search(query, country, kind, limit, db_path=None):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    command_args = [str(Path(__file__).resolve().with_name("mcp_server.py"))]
    if db_path is not None:
        # Passed from the local KnowledgeBase, never model or HTTP input.
        command_args.extend(["--db-path", str(Path(db_path).resolve())])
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
    params = StdioServerParameters(command=sys.executable, args=command_args, env=env)
    args = {"query": query, "limit": limit}
    if country is not None:
        args["country"] = country
    if kind is not None:
        args["kind"] = kind
    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            result = await session.call_tool("search_knowledge", args)
            return _decode_search_result(result)

def search_via_mcp(query, country=None, kind=None, limit=6, db_path=None):
    # Check the optional SDK before opening an asyncio event loop; Windows can
    # prohibit the local event-loop sockets even when stdio is the transport.
    if importlib.util.find_spec('mcp') is None:
        raise RuntimeError('Optional MCP SDK is not installed')
    return asyncio.run(asyncio.wait_for(_search(query, country, kind, limit, db_path), timeout=25))

