"""Exercise the configured model's research code against a real AKShare snapshot."""

import time
import sys

from app.agent import clean_code, stream_research_code, validate_research_code
from app.flow import Flow
from app.research_contract import DataManifest, ResearchRequest
from app import research_jobs

flow = Flow(title="平安银行双均线", summary="2025 年前复权日线，5 日上穿 20 日买入，下穿卖出",
            nodes=[{"id": "d", "label": "平安银行日线"}, {"id": "s", "label": "双均线信号"}],
            edges=[{"source": "d", "target": "s"}])
manifest = DataManifest.model_validate({"sources": [{"id": "bars", "function": "stock_zh_a_hist_tx",
    "kwargs": {"symbol": "sz000001", "start_date": "20250101",
               "end_date": "20251231", "adjust": "qfq"}}]})
intent = "请生成可运行的双均线回测，腾讯日线列名是 date、open、close、high、low、volume。返回指标、资金曲线和交易表。"
previous = ""
repair_job = sys.argv[1] if len(sys.argv) > 1 else None
if repair_job:
    previous = research_jobs.get(repair_job)["code"]
    intent += "\n上次代码错误：self.position.holding 在 AKQuant 0.4.18 不存在。使用 self.get_position(bar.symbol) 返回持仓数量。"
for attempt in range(3):
    code = clean_code("".join(chunk for kind, chunk in stream_research_code(intent, flow, manifest, previous)
                              if kind == "code"))
    try:
        validate_research_code(code, flow)
    except ValueError as exc:
        print("rejected", exc, flush=True)
        previous = code
        intent += "\n上次代码不符合要求：" + str(exc) + "。请完整重写。"
        continue
    job = research_jobs.create(ResearchRequest(flow=flow, manifest=manifest, code=code))
    print("attempt", attempt + 1, "job", job["id"], flush=True)
    for _ in range(240):
        job = research_jobs.get(job["id"])
        if job["status"] in ("completed", "failed"):
            break
        time.sleep(1)
    if job["status"] == "completed":
        print("completed", [(item["name"], item["kind"]) for item in job["artifacts"]], flush=True)
        print("\n".join(job["logs"][-8:]), flush=True)
        break
    print("failed", job.get("error"), flush=True)
    previous = code
    intent += "\n上次运行错误：" + str(job.get("error")) + "。请修复。"
else:
    raise SystemExit("model failed all trials")
