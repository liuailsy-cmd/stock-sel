"""Submit and verify a real job through the public API without an LLM key."""

import json
import os
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app import mcp_jobs
from app.server import app

root = Path(__file__).resolve().parents[1]
request = {
    "flow": {"title": "双 MCP 日线示例", "summary": "第 22 根 K 线买入，第 36 根卖出。",
             "nodes": [{"id": "buy", "label": "买入"}, {"id": "sell", "label": "卖出"}],
             "edges": [{"source": "buy", "target": "sell"}]},
    "manifest": {"schema_version": 2, "requirements": [{
        "id": "daily", "market": "A股", "symbol": "sh600000", "data_type": "OHLCV",
        "frequency": "1d", "start": "2025-01-01", "end": "2025-06-30",
        "adjustment": "qfq"}]},
    "code": (root / "data" / "mcp-smoke" / "job" / "strategy.py").read_text(encoding="utf-8"),
    "refresh_data": os.getenv("MCP_REFRESH") == "1",
    "initial_cash": float(os.getenv("MCP_CASH", "100000")),
}
if os.getenv("MCP_MULTI") == "1":
    request["manifest"]["requirements"].append({
        "id": "second", "market": "A股", "symbol": "sz000001", "data_type": "OHLCV",
        "frequency": "1d", "start": "2025-01-01", "end": "2025-06-30", "adjustment": "qfq"})
if os.getenv("MCP_PYTHON") == "1":
    request["code"] = (root / "examples" / "two_stock_research.py").read_text(encoding="utf-8").replace("pufa", "daily").replace("pingan", "second")
    request["flow"]["title"] = "双标的高级 Python API 回测"
if os.getenv("MCP_FAIL_DETAILS") == "1":
    async def unavailable_details(*_args, **_kwargs):
        raise RuntimeError("测试注入：运行明细服务不可用")
    mcp_jobs.all_details = unavailable_details
with TestClient(app) as client:
    draft = client.post("/api/mcp/plans", json={"flow": request["flow"], "manifest": request["manifest"]})
    draft.raise_for_status()
    confirmed = client.post("/api/mcp/plans/" + draft.json()["id"] + "/confirm")
    confirmed.raise_for_status()
    request["plan_id"] = confirmed.json()["id"]
    response = client.post("/api/mcp/jobs", json=request)
    response.raise_for_status()
    job_id = response.json()["id"]
    for _ in range(180):
        job = client.get(f"/api/mcp/jobs/{job_id}").json()
        if job["status"] in ("completed", "failed"):
            break
        time.sleep(2)
    print(json.dumps({"id": job_id, "status": job["status"], "stage": job["stage"],
                      "error": job.get("error"), "report_error": job.get("report_error"),
                      "rows": job.get("dataset", {}).get("rows"), "method": job.get("execution_method"),
                      "artifacts": len(job.get("artifacts", []))}, ensure_ascii=False))
    if job["status"] != "completed":
        raise SystemExit(1)
    if os.getenv("MCP_FAIL_DETAILS") == "1" and not job.get("report_error"):
        raise SystemExit("运行明细失败时必须保留成功回测并报告错误")
