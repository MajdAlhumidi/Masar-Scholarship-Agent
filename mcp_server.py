"""Real Model Context Protocol server (optional SDK), using local stdio."""
import argparse
from knowledge import KnowledgeBase
from mcp.server.fastmcp import FastMCP

# The parent passes only the embedding configuration needed by this child.
# Do not load .env here: Telegram and admin credentials are unrelated to retrieval.

def build_server(db_path=None):
    mcp = FastMCP("scholarship-knowledge")
    kb = KnowledgeBase(db_path)

    @mcp.tool()
    def search_knowledge(query: str, country: str | None = None, kind: str | None = None, limit: int = 6) -> dict:
        """Search authorized scholarship evidence, keeping official and community sources distinct."""
        if not query.strip() or len(query) > 3500 or not 1 <= limit <= 12:
            raise ValueError("Invalid search parameters")
        if country not in {None, "italy", "hungary", "romania", "uk", "general"} or kind not in {None, "official", "community"}:
            raise ValueError("Invalid filters")
        # Explicit dict wrapper matches structured output from SDK 1.x and
        # JSON text fallback from versions without automatic structured output.
        return {"result": kb.search(query, country=country, kind=kind, limit=limit)}

    @mcp.tool()
    def get_stats() -> dict:
        """Return source inventory counts, not private messages."""
        return kb.stats()

    return mcp

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db-path", default=None, help="Local knowledge database file")
    args = parser.parse_args()
    build_server(args.db_path).run(transport="stdio")

