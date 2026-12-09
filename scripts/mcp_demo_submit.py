"""Submit and verify a real job through the public API without an LLM key."""

import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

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
}
with TestClient(app) as client:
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
                      "rows": job.get("dataset", {}).get("rows")}, ensure_ascii=False))
    if job["status"] != "completed":
        raise SystemExit(1)
