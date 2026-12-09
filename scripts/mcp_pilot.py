"""Run a fixed A-share daily backtest through the two official MCP services."""

import asyncio
import hashlib
import json
import os
import shutil
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]
PILOT = ROOT / "data" / "mcp-smoke"
SHARED = PILOT / "shared"
JOB = PILOT / "job"
IMAGE_TOOLS = "stock-sel-aktools-mcp:0.1"
IMAGE_QUANT = "stock-sel-akquant-mcp:0.1"


@asynccontextmanager
async def server(image, *, network, mounts):
    docker = shutil.which("docker")
    if not docker:
        raise RuntimeError("Docker CLI 不可用")
    args = ["run", "--rm", "-i", "--network", network, "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--pids-limit", "64", "--memory", "1g", "--cpus", "1",
            "--tmpfs", "/tmp:rw,nosuid,size=128m"]
    for source, target, mode in mounts:
        mount = f"type=bind,source={source.resolve().as_posix()},target={target}"
        args += ["--mount", mount + (",readonly" if mode == "ro" else "")]
    args.append(image)
    async with stdio_client(StdioServerParameters(command=docker, args=args)) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


async def call(session, name, arguments):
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
        page = await call(session, "get_run_details", {"run_id": run_id, "section": section,
                                                       "offset": len(rows), "limit": 100})
        rows.extend(page["rows"])
        if len(rows) >= page["total"]:
            return {"total": page["total"], "rows": rows}


async def run():
    SHARED.mkdir(parents=True, exist_ok=True)
    JOB.mkdir(parents=True, exist_ok=True)
    parameters = {"symbol": "sh600000", "start_date": "20250101",
                  "end_date": "20250630", "adjust": "qfq"}
    async with server(IMAGE_TOOLS, network="bridge", mounts=[(SHARED, "/shared", "rw")]) as tools:
        discovered = await call(tools, "search_interfaces", {"keyword": "A股 日线"})
        described = await call(tools, "describe_interface", {"name": "stock_zh_a_hist_tx"})
        saved = await call(tools, "save_data", {"name": "stock_zh_a_hist_tx", "params": parameters})
        if "path" not in saved:
            raise RuntimeError("AKTools save_data 返回格式：" + json.dumps(saved, ensure_ascii=False)[:1200])
    source = Path(saved["path"].replace("/shared/", str(SHARED) + os.sep))
    if not source.is_file() or saved["total_rows"] < 30:
        raise RuntimeError("AKTools 未保存完整日线数据")
    raw = source.read_bytes()
    snapshot = JOB / "quotes.csv"
    snapshot.write_bytes(raw)
    sha256 = hashlib.sha256(raw).hexdigest()
    strategy = JOB / "strategy.py"
    strategy.write_text(
        "from akquant import Strategy\n"
        "class Demo(Strategy):\n"
        "    def __init__(self):\n"
        "        super().__init__()\n"
        "        self.count = 0\n"
        "    def on_bar(self, bar):\n"
        "        self.count += 1\n"
        "        if self.count == 22: self.buy(symbol=bar.symbol, quantity=100)\n"
        "        if self.count == 36: self.sell(symbol=bar.symbol, quantity=100)\n",
        encoding="utf-8")
    async with server(IMAGE_QUANT, network="none", mounts=[(JOB, "/job", "rw")]) as quant:
        checked = await call(quant, "check_strategy", {"path": "strategy.py"})
        if not checked.get("ok"):
            raise RuntimeError("策略检查失败：" + json.dumps(checked, ensure_ascii=False))
        dataset = await call(quant, "prepare_data", {"spec": {"source": "file", "path": "quotes.csv", "symbol": "sh600000"}})
        backtest = await call(quant, "run_backtest", {"path": "strategy.py", "dataset_id": dataset["dataset_id"],
                                                    "config": {"initial_cash": 100000, "broker_profile": "cn_stock_standard"}, "timeout_s": 90})
        if backtest.get("status") != "ok":
            raise RuntimeError("回测失败：" + json.dumps(backtest, ensure_ascii=False))
        details = {}
        for section in ("trades", "equity"):
            details[section] = await all_details(quant, backtest["run_id"], section)
    output = {"title": "官方 MCP 双服务示例回测", "source": saved["source"], "interface": saved["name"],
              "rows": saved["total_rows"], "columns": saved["columns"], "sha256": sha256,
              "discovery_total": discovered.get("total"), "alternatives": described.get("alternatives", []),
              "check": checked, "dataset": dataset, "backtest": backtest, "details": details,
              "network": {"aktools": "bridge", "akquant": "none"}}
    (PILOT / "result.json").write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"source": saved["source"], "rows": saved["total_rows"],
                      "sha256": sha256, "status": backtest["status"], "run_id": backtest["run_id"]}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(run())
