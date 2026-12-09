"""Planning and strategy authors grounded in current official MCP tool results."""

import asyncio
import json
import tempfile
from pathlib import Path

from app.agent import _completion, _json_content, clean_code, configured
from app.flow import Flow
from app.mcp_contract import SemanticManifest
from app.mcp_jobs import QUANT_IMAGE
from app.mcp_runtime import call_tool, mcp_server


def plan(intent: str):
    if not configured():
        raise RuntimeError("尚未配置 AGENT_MODEL 和 AGENT_API_KEY")
    system = ("你是量化任务规划 Agent。只输出 JSON 对象，键为 flow、manifest、assumptions、steps。"
              "flow 必须有 title、summary、至少两个 nodes 和一条 edges；"
              "manifest 是 {schema_version:2,requirements:[{id,market,symbol,data_type,frequency,start,end,adjustment,required_fields}],notes}。"
              "数据需求仅写语义，不写提供方或接口名称。日期使用 YYYY-MM-DD。"
              "当前 MCP 路径支持沪深 A股 sh/sz 标的、OHLCV、1d，可包含多个标的；其它需求须在 assumptions 说明执行限制。"
              "用户没给出的标的、日期、复权和费用，作为待确认假设写入 assumptions，不声称已经确认。"
              "steps 为规划、采集、策略检查、回测、报告的简短说明。")
    reply = _json_content(_completion([{"role": "system", "content": system},
                                       {"role": "user", "content": intent}], 3000))
    return {"flow": Flow.model_validate(reply["flow"]).model_dump(),
            "manifest": SemanticManifest.model_validate(reply["manifest"]).model_dump(mode="json"),
            "assumptions": reply.get("assumptions", []), "steps": reply.get("steps", [])}


async def _write_code(flow: Flow, manifest: SemanticManifest, current_code: str):
    with tempfile.TemporaryDirectory(prefix="stock-sel-code-") as temp:
        work = Path(temp)
        async with mcp_server(QUANT_IMAGE, network="none", mounts=[(work, "/job", False)]) as session:
            api = await call_tool(session, "search_api", {"query": "Strategy on_bar order_target_percent buy sell", "limit": 8})
            guide = await call_tool(session, "get_guide", {"topic": "strategy-skeleton"})
            buy_api = await call_tool(session, "get_api", {"name": "Strategy.buy"})
            sell_api = await call_tool(session, "get_api", {"name": "Strategy.sell"})
            system = ("你是 AKQuant 策略编写 Agent。只输出完整 Python 代码，不要 Markdown。"
                      "使用 from akquant import Strategy 定义类式策略，按确认规则编写 on_bar。"
                      "只读固定行情数据由平台通过 MCP prepare_data 提供。"
                      "不要写采集代码、文件路径、网络请求、运行回测或自行生成指标。"
                      "当前 API 查询：" + json.dumps(api, ensure_ascii=False)[:10000] +
                      "\n当前官方指南：" + json.dumps(guide, ensure_ascii=False)[:10000] +
                      "\n买入接口：" + json.dumps(buy_api, ensure_ascii=False)[:5000] +
                      "\n卖出接口：" + json.dumps(sell_api, ensure_ascii=False)[:5000])
            prompt = ("规则：" + flow.model_dump_json() + "\n数据需求：" + manifest.model_dump_json() +
                      "\n当前代码：" + current_code)
            code = current_code
            for attempt in range(1, 4):
                raw = _completion([{"role": "system", "content": system},
                                   {"role": "user", "content": prompt}], 4000)["content"]
                try:
                    code = clean_code(raw)
                    (work / "strategy.py").write_text(code, encoding="utf-8")
                    checked = await call_tool(session, "check_strategy", {"path": "strategy.py"})
                except SyntaxError as exc:
                    code = raw
                    checked = {"ok": False, "diagnostics": [{"message": f"第 {exc.lineno} 行：{exc.msg}"}]}
                if checked.get("ok"):
                    break
                prompt = ("请修复以下官方 MCP 静态检查错误，保留确认规则并输出完整代码。"
                          "\n原代码：" + code + "\n检查结果：" + json.dumps(checked, ensure_ascii=False)[:5000])
            return {"status": "ok" if checked.get("ok") else "failed", "code": code,
                    "check": checked, "api_reference": api, "attempts": attempt,
                    "error": None if checked.get("ok") else "策略连续 3 次静态检查失败；代码与诊断已保留"}


def write_code(flow: Flow, manifest: SemanticManifest, current_code: str = ""):
    if not configured():
        raise RuntimeError("尚未配置 AGENT_MODEL 和 AGENT_API_KEY")
    return asyncio.run(_write_code(flow, manifest, current_code))
