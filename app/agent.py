"""Optional OpenAI-compatible streaming code author for the strategy panel."""

import ast
import json
import os
import inspect
from pathlib import Path
from urllib.request import Request, urlopen

import keyring

from app.flow import Flow
from app.research_contract import DataManifest

SKILL = Path(__file__).resolve().parents[1] / ".agents" / "skills" / "akquant-strategy" / "SKILL.md"
SERVICE = "stock-sel-siliconflow"
ACCOUNT = "strategy-agent"
DEFAULT_MODEL = "deepseek-ai/DeepSeek-V4-Flash"


def api_key() -> str | None:
    return os.getenv("SILICONFLOW_API_KEY") or keyring.get_password(SERVICE, ACCOUNT)


def configured() -> bool:
    return bool(api_key())


def _endpoint() -> str:
    return os.getenv("SILICONFLOW_BASE_URL", "https://api.siliconflow.cn/v1").rstrip("/") + "/chat/completions"


def _completion(messages: list[dict], max_tokens: int = 3000) -> dict:
    body = json.dumps({"model": os.getenv("SILICONFLOW_MODEL", DEFAULT_MODEL),
                       "messages": messages, "stream": False, "max_tokens": max_tokens}).encode()
    request = Request(_endpoint(), data=body, headers={
        "Authorization": "Bearer " + (api_key() or ""), "Content-Type": "application/json"})
    with urlopen(request, timeout=180) as response:
        return json.load(response)["choices"][0]["message"]


def _json_content(message: dict) -> dict:
    reply = (message.get("content") or "").strip()
    if reply.startswith("```"):
        reply = "\n".join(reply.splitlines()[1:-1]).strip()
    return json.loads(reply)


def chat(messages: list[dict], current_flow: Flow | None) -> dict:
    """Main agent: answer ordinary messages and delegate strategy changes to drawing."""
    system = ("你是策略实验室的主助手，可以正常对话、解释已有流程和回答问题。"
              "用户要求创建或修改策略、回测、组合、优化或研究任务时，action 为 draw；其他情况为 chat。"
              "不要把普通问候或问题强行解释成画图任务。"
              "只返回 JSON：{\"action\":\"chat 或 draw\",\"reply\":\"给用户的自然语言回复\"}。"
              "涉及模拟交易时，根据用户要求说明数据频率、信号与成交假设。")
    conversation = [{"role": "system", "content": system}]
    if current_flow:
        conversation.append({"role": "system", "content": "当前流程：" + current_flow.model_dump_json()})
    conversation.extend(messages[-12:])
    result = _completion(conversation, 1200)
    content = _json_content(result)
    if content.get("action") not in ("chat", "draw") or not isinstance(content.get("reply"), str):
        raise ValueError("主助手返回格式错误")
    return {**content, "reasoning": result.get("reasoning_content") or ""}


def propose_flow(messages: list[dict], current_flow: Flow | None) -> tuple[Flow, str]:
    """Ask the model for a graph that explains the user's unconstrained rule."""
    system = (
        "你是量化研究规则分析助手。根据对话生成可供用户确认的规则流程图。"
        "不要限制策略为双均线或固定指标模板。只返回 JSON 对象："
        '{"title":"...","summary":"...","nodes":[{"id":"n1","label":"...","detail":"..."}],'
        '"edges":[{"source":"n1","target":"n2","label":"..."}]}。'
        "节点清楚表达数据、计算、判断、交易与退出的实际依赖；如要求不完整，在 summary 中明确需要确认的假设。"
        "按用户需求描述数据频率、标的与模拟成交假设；不要预设单股日线或固定指标。"
        "没有提供的数据、手续费或市场规则要标成待确认，不要声称已模拟。"
    )
    conversation = [{"role": "system", "content": system}]
    if current_flow:
        conversation.append({"role": "assistant", "content": "当前待修改流程图：" + current_flow.model_dump_json()})
    conversation.extend(messages[-12:])
    result = _completion(conversation)
    return Flow.model_validate(_json_content(result)), result.get("reasoning_content") or ""


def propose_manifest(messages: list[dict], flow: Flow) -> DataManifest:
    """Model chooses installed AKShare functions; validate against live library exports."""
    import akshare as ak
    from app import research_jobs
    from app.sandbox import DockerUnavailable
    names = [name for name, value in vars(ak).items() if not name.startswith("_") and callable(value)]
    system = ("为用户确认的研究规则生成 AKShare 数据清单。只返回 JSON："
              '{"sources":[{"id":"bars","function":"stock_zh_a_hist_em","kwargs":{"symbol":"000001",'
              '"period":"daily","start_date":"20240101","end_date":"20251231","adjust":"qfq"},'
              '"description":"...","symbol":"...","frequency":"...","adjustment":"...","fields":[]}],"notes":"..."}。'
              "可选函数必须来自当前安装版本的公开 AKShare 导出；不要猜测不存在的接口。"
              "参数只使用普通 JSON 值，不提供 URL、路径、令牌或付费源。"
              "日期和代码按用户实际要求填写，不擅自固定浦发银行。"
              "用户未说明的重要口径在 notes 中写明假设。"
              "可选函数列表：" + ",".join(names))
    prompt = "规则：" + flow.model_dump_json() + "\n对话：" + json.dumps(messages[-8:], ensure_ascii=False)
    previous_error = ""
    failed_functions = set()
    for _ in range(3):
        result = _completion([{"role": "system", "content": system},
                              {"role": "user", "content": prompt + previous_error}], 2500)
        try:
            manifest = DataManifest.model_validate(_json_content(result))
            for source in manifest.sources:
                if source.function in failed_functions:
                    raise ValueError(f"{source.function} 刚才试采集失败，请换数据源")
                fn = getattr(ak, source.function, None)
                if not callable(fn) or source.function.startswith("_"):
                    raise ValueError(f"当前版本无接口 {source.function}")
                signature = inspect.signature(fn)
                signature.bind(**source.kwargs)
            try:
                snapshots = research_jobs.validate_manifest(manifest)
            except DockerUnavailable:
                return manifest
            except RuntimeError as exc:
                failed_functions.update(source.function for source in manifest.sources)
                raise ValueError("隔离试采集失败：" + str(exc)[-1200:]) from exc
            for source, snapshot in zip(manifest.sources, snapshots):
                if not source.fields:
                    source.fields = snapshot["columns"]
            return manifest
        except (ValueError, TypeError) as exc:
            previous_error = (f"\n上次清单无效：{exc}。请修正全部数据源。"
                              "如果东方财富 push2 限流，不要重复请求它；可检查当前版本的腾讯等替代接口。")
    raise ValueError("数据清单连续 3 次验证失败：" + previous_error)


def stream_research_code(intent: str, flow: Flow, manifest: DataManifest, current_code: str):
    """Stream arbitrary AKQuant research code, with a stable dataset interface."""
    system = SKILL.read_text(encoding="utf-8") + (
        "当前依赖版本：akshare==1.20.74、akquant==0.4.18。以确认的规则流程和数据清单为准。"
        "核对数据源原始列名并在代码中明确映射，不能假定只有单股日线。"
        "\n编写完整 Python 研究任务，定义 run(datasets) 并返回 dict[str, 可序列化值或 pandas DataFrame/Series]。"
        "datasets 是以数据清单 source.id 为键的原始 AKShare 数据，不预设单股、日线或列名。"
        "可以使用 AKQuant 当前版本公开 API，完成用户确认的回测、组合、优化或分析要求。"
        "只要用户要求回测，必须调用 AKQuant 的 run_backtest；禁止自己实现撮合、手续费、权益曲线或完整回测循环。"
        "可参考：import akquant as aq; from akquant.backtest.fill_mode import NextOpen;"
        " result=aq.run_backtest(strategy=YourStrategy,data=data,initial_cash=100000,broker_profile='cn_stock_standard',fill_policy=NextOpen())。"
        "AKQuant 0.4.18 的持仓数量接口是 self.get_position(bar.symbol)，返回 float；不要用 self.position、self.position.quantity 或 self.position.holding。"
        "策略回调用 on_bar(self, bar)，订单调用 self.order_target_percent(symbol=bar.symbol,target_percent=0.4)。"
        "已验证示例：class S(aq.Strategy):\n"
        " def __init__(self): super().__init__(); self.warmup_period=21\n"
        " def on_bar(self,bar):\n"
        "  closes=self.get_history(count=20,symbol=bar.symbol,field='close')\n"
        "  if len(closes)<20: return\n"
        "  held=self.get_position(bar.symbol)\n"
        "  if held==0 and closes[-1]>closes.mean(): self.order_target_percent(symbol=bar.symbol,target_percent=0.4)\n"
        "如果是 A 股日线回测，应明确 NextOpen 和中国股票费用规则；其它频率按需求处理。"
        "回测应输出指标表、资金曲线和交易表，核对策略回调有执行；不要声称未提供的停牌、涨跌停已模拟。"
        "回测的返回 dict 还必须包含保留键 __backtest_report__，值为普通 JSON dict："
        "schema_version=1、strategy=规则摘要、currency=币种、adjustment=复权口径、"
        "execution=包含初始资金/费用/成交方式的 dict、"
        "equity=[{'date':'YYYY-MM-DD','value':权益数值},...]，可选 trades=[{'date':成交日,"
        "'symbol':标的,'side':买卖方向,'quantity':数量,'price':成交价,'net_pnl':已实现盈亏},...]；"
        "有可比基准时可选 benchmark={'name':来源,'adjustment':复权口径,'currency':币种,"
        "'equity':[日期和值,...]}。这些数据应从 AKQuant 回测结果提取，按日期升序；"
        "此保留键只用于生成报告，其它具名产物仍照常返回。"
        "AKQuant 0.4.18 的 BacktestResult 可用 result.metrics_df、result.trades_df、result.equity_curve_daily 提取可展示产物。"
        "不要返回 result.metrics 的包装器或 result.trades 的对象列表；它们不能直接序列化。"
        "传给 AKQuant 的行情 DataFrame 必须有真实 symbol 列，不能让交易结果出现 BENCHMARK。"
        "不要联网、读宿主文件或使用未提供的数据。只输出代码，不用 Markdown 围栏。"
    )
    body = json.dumps({"model": os.getenv("SILICONFLOW_MODEL", DEFAULT_MODEL), "stream": True,
                       "messages": [{"role": "system", "content": system},
                                    {"role": "user", "content":
                                     f"已确认规则：{flow.model_dump_json()}\n数据清单：{manifest.model_dump_json()}"
                                     f"\n当前代码：{current_code}\n用户要求：{intent}"}]}, ensure_ascii=False).encode()
    request = Request(_endpoint(), data=body, headers={"Authorization": "Bearer " + (api_key() or ""),
                                                       "Content-Type": "application/json"})
    with urlopen(request, timeout=120) as response:
        for line in response:
            if not line.startswith(b"data: "):
                continue
            payload = line[6:].strip()
            if payload == b"[DONE]":
                break
            delta = json.loads(payload).get("choices", [{}])[0].get("delta", {})
            if delta.get("reasoning_content"):
                yield "reasoning", delta["reasoning_content"]
            if delta.get("content"):
                yield "code", delta["content"]


def stream_code(intent: str, rules: Flow, current_code: str):
    endpoint = _endpoint()
    system = SKILL.read_text(encoding="utf-8") + (
        "\n以下是本项目 AKQuant 0.4.18 已验证的 API 形态，仅参考接口，交易条件必须按用户确认的流程编写："
        "\nfrom akquant import Bar, Strategy"
        "\nclass Example(Strategy):"
        "\n    def __init__(self):"
        "\n        super().__init__()"
        "\n        self.warmup_period = 21"
        "\n    def on_bar(self, bar: Bar):"
        "\n        closes = self.get_history(count=21, symbol=bar.symbol, field='close')"
        "\n        if len(closes) < 21: return"
        "\n        position = self.get_position(bar.symbol)"
        "\n        if position == 0: self.order_target_percent(symbol=bar.symbol, target_percent=0.5)"
        "\n不要在策略内传 fill_policy；执行器已经统一设置 NextOpen。"
        "\n只输出完整 Python 策略代码，不输出 Markdown 代码围栏。生成代码供用户审阅；不要声称它已通过回测。"
    )
    body = json.dumps({
        "model": os.getenv("SILICONFLOW_MODEL", DEFAULT_MODEL), "stream": True,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": f"用户已确认的规则流程：{rules.model_dump_json()}\n当前代码（如果有）：\n{current_code}\n用户新要求：{intent}\n请生成完整的 AKQuant Strategy 类，只使用日线 OHLCV 数据。"},
        ],
    }).encode("utf-8")
    request = Request(endpoint, data=body, headers={
        "Authorization": "Bearer " + (api_key() or ""),
        "Content-Type": "application/json",
    })
    with urlopen(request, timeout=90) as response:
        for line in response:
            if not line.startswith(b"data: "):
                continue
            payload = line[6:].strip()
            if payload == b"[DONE]":
                break
            event = json.loads(payload)
            delta = event.get("choices", [{}])[0].get("delta", {})
            if delta.get("reasoning_content"):
                yield "reasoning", delta["reasoning_content"]
            if delta.get("content"):
                yield "code", delta["content"]


def clean_code(text: str) -> str:
    """Normalize a model reply and reject non-Python completions."""
    code = text.strip()
    if code.startswith("```"):
        lines = code.splitlines()
        lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines.pop()
        code = "\n".join(lines).strip()
    ast.parse(code)
    return code + "\n"


def validate_research_code(code: str, flow: Flow) -> None:
    """Reject a hand-rolled simulator when the confirmed task is a backtest."""
    purpose = flow.title + flow.summary + " ".join(node.label + node.detail for node in flow.nodes)
    if not any(word in purpose for word in ("回测", "买入", "卖出", "开仓", "平仓", "交易")):
        return
    tree = ast.parse(code)
    module_aliases = {alias.asname or alias.name for node in ast.walk(tree)
                      if isinstance(node, ast.Import) for alias in node.names
                      if alias.name == "akquant"}
    direct_names = {alias.asname or alias.name for node in ast.walk(tree)
                    if isinstance(node, ast.ImportFrom) and node.module == "akquant"
                    for alias in node.names if alias.name == "run_backtest"}
    used = any(isinstance(node, ast.Call) and (
        isinstance(node.func, ast.Name) and node.func.id in direct_names or
        isinstance(node.func, ast.Attribute) and node.func.attr == "run_backtest" and
        isinstance(node.func.value, ast.Name) and node.func.value.id in module_aliases)
        for node in ast.walk(tree))
    if not used:
        raise ValueError("回测任务必须使用 AKQuant 的 run_backtest；不能自行编写撮合或收益回测循环")
