"""Build a fixed, evidence-based report from explicit backtest output."""

import math
import statistics
from datetime import date


def _series(rows, label):
    if not isinstance(rows, list) or len(rows) < 2:
        raise ValueError(f"{label}至少需要两个日期和值")
    clean = []
    for row in rows:
        day = date.fromisoformat(str(row["date"])[:10]).isoformat()
        value = float(row["value"])
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{label}包含无效数值")
        clean.append({"date": day, "value": value})
    if any(a["date"] >= b["date"] for a, b in zip(clean, clean[1:])):
        raise ValueError(f"{label}日期重复或未排序")
    return clean


def _drawdown(values):
    peak = values[0]
    peak_index = 0
    worst = 0.0
    interval = (0, 0)
    for index, value in enumerate(values):
        if value > peak:
            peak, peak_index = value, index
        depth = value / peak - 1
        if depth < worst:
            worst, interval = depth, (peak_index, index)
    return worst, interval


def _metric(value, unit, formula, reason=None):
    return {"value": value, "unit": unit, "formula": formula,
            "status": "available" if value is not None else "unavailable", "reason": reason}


def build_report(source, *, title, run_id, snapshots):
    """Return a report or raise ValueError for unusable core equity data."""
    if not isinstance(source, dict) or source.get("schema_version") != 1:
        raise ValueError("缺少版本化回测报告输入")
    equity = _series(source.get("equity"), "权益曲线")
    values = [point["value"] for point in equity]
    daily = [b / a - 1 for a, b in zip(values, values[1:])]
    total = values[-1] / values[0] - 1
    drawdown, (peak, trough) = _drawdown(values)
    annual = (values[-1] / values[0]) ** (252 / len(daily)) - 1 if len(daily) >= 20 else None
    volatility = statistics.stdev(daily) * math.sqrt(252) if len(daily) >= 20 else None
    sharpe = statistics.mean(daily) / statistics.stdev(daily) * math.sqrt(252) if len(daily) >= 20 and statistics.stdev(daily) else None
    metrics = {
        "total_return": _metric(total, "%", "期末权益 / 期初权益 − 1"),
        "annual_return": _metric(annual, "%", "(期末权益 / 期初权益)^(252 / 交易日数) − 1", "少于20个收益观测" if annual is None else None),
        "max_drawdown": _metric(drawdown, "%", "权益相对历史峰值的最大跌幅"),
        "volatility": _metric(volatility, "%", "逐日收益标准差 × √252", "少于20个收益观测" if volatility is None else None),
        "sharpe": _metric(sharpe, "倍", "逐日平均收益 / 逐日收益标准差 × √252；无风险利率取0", "样本不足或收益无波动" if sharpe is None else None),
    }
    trades = source.get("trades")
    if not isinstance(trades, list):
        trades = None
    closed = [t for t in trades or [] if isinstance(t, dict) and t.get("net_pnl") is not None]
    pnl = [float(t["net_pnl"]) for t in closed]
    if not all(math.isfinite(v) for v in pnl):
        raise ValueError("交易盈亏包含无效数值")
    wins = [v for v in pnl if v > 0]
    losses = [v for v in pnl if v < 0]
    metrics["closed_trades"] = _metric(len(closed) if trades is not None else None, "笔", "有已实现盈亏的平仓交易数", "缺少交易表" if trades is None else None)
    metrics["win_rate"] = _metric(len(wins) / len(pnl) if pnl else None, "%", "盈利平仓交易数 / 已平仓交易数", "无已平仓交易" if not pnl else None)
    metrics["profit_loss_ratio"] = _metric(statistics.mean(wins) / abs(statistics.mean(losses)) if wins and losses else None, "倍", "平均盈利 / 平均亏损绝对值", "需要盈利和亏损交易" if not (wins and losses) else None)
    benchmark = None
    benchmark_reason = "未提供基准"
    if source.get("benchmark") is not None:
        try:
            raw = source["benchmark"]
            if not isinstance(raw, dict) or not all(raw.get(k) for k in ("name", "adjustment", "currency")):
                raise ValueError("缺少基准来源、复权或币种信息")
            if not source.get("currency") or not source.get("adjustment"):
                raise ValueError("缺少策略币种或复权口径，无法比较基准")
            if source["currency"] != raw["currency"] or source["adjustment"] != raw["adjustment"]:
                raise ValueError("基准与策略的币种或复权口径不一致")
            benchmark = _series(raw.get("equity"), "基准曲线")
            if [x["date"] for x in benchmark] != [x["date"] for x in equity]:
                raise ValueError("基准与策略日期不对齐")
            benchmark_reason = None
        except (ValueError, KeyError, TypeError) as exc:
            benchmark = None
            benchmark_reason = str(exc)
    if benchmark:
        base_values = [x["value"] for x in benchmark]
        base_return = base_values[-1] / base_values[0] - 1
        base_daily = [b / a - 1 for a, b in zip(base_values, base_values[1:])]
        excess_daily = [a - b for a, b in zip(daily, base_daily)]
        excess_curve = [(values[i] / values[0]) / (base_values[i] / base_values[0]) for i in range(len(values))]
        excess_drawdown, _ = _drawdown(excess_curve)
        base_variance = statistics.variance(base_daily) if len(base_daily) >= 20 else 0
        beta = statistics.covariance(daily, base_daily) / base_variance if base_variance else None
        alpha = (statistics.mean(daily) - beta * statistics.mean(base_daily)) * 252 if beta is not None else None
        tracking = statistics.stdev(excess_daily) if len(excess_daily) >= 20 else 0
        information = statistics.mean(excess_daily) / tracking * math.sqrt(252) if tracking else None
        metrics["benchmark_return"] = _metric(base_return, "%", "基准期末 / 期初 − 1")
        metrics["excess_return"] = _metric(total - base_return, "%", "策略收益 − 基准收益")
        metrics["excess_drawdown"] = _metric(excess_drawdown, "%", "策略与基准相对净值的最大回撤")
        metrics["alpha"] = _metric(alpha, "%", "(策略日均收益 − 贝塔 × 基准日均收益) × 252；无风险利率取0", "样本不足或基准无波动" if alpha is None else None)
        metrics["beta"] = _metric(beta, "倍", "策略与基准逐日收益协方差 / 基准收益方差", "样本不足或基准无波动" if beta is None else None)
        metrics["information_ratio"] = _metric(information, "倍", "逐日超额收益均值 / 标准差 × √252", "样本不足或超额收益无波动" if information is None else None)
    else:
        for key, unit in (("benchmark_return", "%"), ("excess_return", "%"), ("excess_drawdown", "%"), ("alpha", "%"), ("beta", "倍"), ("information_ratio", "倍")):
            metrics[key] = _metric(None, unit, "需可比基准", benchmark_reason)
    observations = [f"策略在 {equity[0]['date']} 至 {equity[-1]['date']} 的累计收益为 {total:.2%}。",
                    f"最大回撤为 {drawdown:.2%}，峰值日 {equity[peak]['date']}，谷值日 {equity[trough]['date']}。"]
    if pnl:
        observations.append(f"{len(pnl)} 笔已平仓交易中，{len(wins)} 笔盈利、{len(losses)} 笔亏损。")
    suggestions = [f"本次样本为 {equity[0]['date']} 至 {equity[-1]['date']}；用不同时段或标的复测，检查结果是否依赖当前样本。",
                   f"本次累计收益 {total:.2%}，已平仓 {len(pnl)} 笔；调整费用与滑点假设，检查结果对交易成本的敏感性。"]
    if not pnl:
        suggestions.append("检查信号、订单与持仓记录，确认未产生已平仓交易的原因。")
    return {"schema_version": 1, "run_id": run_id, "title": title, "status": "available",
            "start": equity[0]["date"], "end": equity[-1]["date"], "snapshots": snapshots,
            "strategy": source.get("strategy") or "按本次保存的研究代码执行",
            "execution": source.get("execution") or {}, "metrics": metrics,
            "max_drawdown_interval": [equity[peak]["date"], equity[trough]["date"]],
            "equity": equity, "benchmark": benchmark, "benchmark_name": source.get("benchmark", {}).get("name") if isinstance(source.get("benchmark"), dict) else None,
            "benchmark_reason": benchmark_reason,
            "daily_pnl": [{"date": equity[i]["date"], "value": values[i] - values[i-1]} for i in range(1, len(values))],
            "trades": trades, "observations": observations, "suggestions": suggestions,
            "limitations": ["历史回测不能预测未来表现。", "未提供的数据约束不能视为已模拟。"]}
