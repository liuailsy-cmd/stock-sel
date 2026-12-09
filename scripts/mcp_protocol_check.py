"""Small contract check for the official AKQuant MCP discovery tools."""

import asyncio
import json
import tempfile
from pathlib import Path

from app.mcp_jobs import QUANT_IMAGE
from app.mcp_runtime import call_tool, mcp_server


async def main():
    with tempfile.TemporaryDirectory(prefix="stock-sel-protocol-") as temp:
        async with mcp_server(QUANT_IMAGE, network="none", mounts=[(Path(temp), "/job", False)]) as session:
            results = {}
            for name, args in (("search_api", {"query": "Strategy.buy", "limit": 3}),
                               ("get_api", {"name": "Strategy.buy"}),
                               ("get_api", {"name": "Strategy.sell"}),
                               ("get_guide", {"topic": "strategy-skeleton"})):
                result = await call_tool(session, name, args)
                results[name + ":" + (args.get("name") or args.get("topic") or "search")] = bool(result)
            print(json.dumps(results, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
