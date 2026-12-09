"""Run a real two-source AKShare + AKQuant smoke job using installed Docker images."""

import time
from pathlib import Path

from app.flow import Flow
from app.research_contract import ResearchRequest, DataManifest
from app import research_jobs

flow = Flow(title="双标的趋势试运行", summary="验证通用数据清单与多标的 AKQuant 入口",
            nodes=[{"id": "data", "label": "两只股票日线"}, {"id": "result", "label": "组合回测"}],
            edges=[{"source": "data", "target": "result"}])
manifest = DataManifest.model_validate({"sources": [
    {"id": "pufa", "function": "stock_zh_a_hist_tx", "kwargs":
     {"symbol": "sh600000", "start_date": "20250101", "end_date": "20250630", "adjust": "qfq"}},
    {"id": "pingan", "function": "stock_zh_a_hist_tx", "kwargs":
     {"symbol": "sz000001", "start_date": "20250101", "end_date": "20250630", "adjust": "qfq"}},
]})
code = (Path(__file__).resolve().parents[1] / "examples" / "two_stock_research.py").read_text(encoding="utf-8")
job = research_jobs.create(ResearchRequest(flow=flow, manifest=manifest, code=code))
print("job", job["id"], flush=True)
for _ in range(240):
    job = research_jobs.get(job["id"])
    if job["status"] in ("completed", "failed"):
        print(job["status"], job["stage"], flush=True)
        print("\n".join(job["logs"][-15:]), flush=True)
        print([(item["name"], item["kind"]) for item in job["artifacts"]], flush=True)
        raise SystemExit(0 if job["status"] == "completed" else 1)
    time.sleep(1)
raise SystemExit("job timeout")
