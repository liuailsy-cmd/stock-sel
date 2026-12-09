"""Inspect the live official AKTools catalog used for source selection."""

import asyncio
import json
import tempfile
from pathlib import Path

from app.mcp_jobs import TOOLS_IMAGE
from app.mcp_runtime import call_tool, mcp_server


async def main():
    with tempfile.TemporaryDirectory(prefix="stock-sel-catalog-") as temp:
        async with mcp_server(TOOLS_IMAGE, network="bridge", mounts=[(Path(temp), "/shared", False)]) as session:
            result = await call_tool(session, "search_interfaces", {"keyword": "A股 日线"})
            chosen = [item for item in result["items"] if item["name"].startswith("stock_zh_a_hist_") and "min" not in item["name"]]
            descriptions = {item["name"]: await call_tool(session, "describe_interface", {"name": item["name"]}) for item in chosen}
            print(json.dumps({"total": result["total"], "items": chosen, "descriptions": descriptions}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
