"""Bounded stdio clients for official MCP servers inside Docker containers."""

import json
import shutil
from contextlib import asynccontextmanager

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


@asynccontextmanager
async def mcp_server(image, *, network, mounts, home=None):
    docker = shutil.which("docker")
    if not docker:
        raise RuntimeError("Docker CLI 不可用")
    args = ["run", "--rm", "-i", "--network", network, "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--pids-limit", "64", "--memory", "1g", "--cpus", "1",
            "--tmpfs", "/tmp:rw,nosuid,size=128m"]
    for source, target, readonly in mounts:
        mount = f"type=bind,source={source.resolve().as_posix()},target={target}"
        args += ["--mount", mount + (",readonly" if readonly else "")]
    if home:
        args += ["--env", f"AKQUANT_MCP_HOME={home}"]
    args.append(image)
    async with stdio_client(StdioServerParameters(command=docker, args=args)) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


async def call_tool(session, name, arguments):
    result = await session.call_tool(name, arguments)
    if result.is_error:
        raise RuntimeError(f"{name}: " + " ".join(getattr(item, "text", "") for item in result.content))
    if result.structured_content is not None:
        payload = result.structured_content
        return payload["result"] if isinstance(payload, dict) and set(payload) == {"result"} else payload
    for item in result.content:
        if getattr(item, "text", None):
            return json.loads(item.text)
    raise RuntimeError(f"{name} 未返回结构化结果")


async def all_details(session, run_id, section):
    rows = []
    while True:
        page = await call_tool(session, "get_run_details", {"run_id": run_id, "section": section,
                                                         "offset": len(rows), "limit": 100})
        rows.extend(page["rows"])
        if len(rows) >= page["total"]:
            return {"total": page["total"], "rows": rows}
