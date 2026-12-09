"""Trusted container entrypoint. The strategy module is untrusted input."""

import hashlib
import importlib.util
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import akquant as aq
import pandas as pd
from akquant.backtest.fill_mode import NextOpen

JOB = Path(os.environ.get("STOCK_SEL_JOB", "/job"))


def main():
    logs = []
    def log(message):
        logs.append(message)
        print("@@LOG@@" + message, flush=True)
    config = json.loads((JOB / "config.json").read_text(encoding="utf-8"))
    data = pd.read_csv(JOB / "quotes.csv", parse_dates=["date"])
    data = data.loc[(data.date >= config["start"]) & (data.date <= config["end"])].copy()
    data = data.sort_values("date").drop_duplicates("date")
    if len(data) < 30:
        raise ValueError("所选区间少于 30 根日线")
    log(f"行情加载：{len(data)} 根日线，{data.date.min().date()} 至 {data.date.max().date()}")
    data["symbol"] = "sh600000"
    spec = importlib.util.spec_from_file_location("user_strategy", JOB / "strategy.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    strategies = [value for value in vars(module).values()
                  if isinstance(value, type) and issubclass(value, aq.Strategy) and value is not aq.Strategy
                  and value.__module__ == module.__name__]
    if len(strategies) != 1:
        raise ValueError("代码必须定义且仅定义一个 AKQuant Strategy 子类")
    strategy = strategies[0]
    log(f"策略加载：{strategy.__name__}")
    if strategy.on_bar is aq.Strategy.on_bar:
        raise ValueError("策略未实现 on_bar(self, bar)；init/next/handle_bar 不会被当前 AKQuant 回测入口调用")
    bar_calls = [0]
    original_on_bar = strategy.on_bar
    def counted_on_bar(self, bar):
        bar_calls[0] += 1
        return original_on_bar(self, bar)
    strategy.on_bar = counted_on_bar
    log("回测开始：初始资金 100000 元；信号按日线处理，委托下一交易日开盘撮合")
    result = aq.run_backtest(strategy=strategy, data=data, initial_cash=100_000,
                             broker_profile="cn_stock_standard", fill_policy=NextOpen())
    if bar_calls[0] == 0:
        raise ValueError("策略 on_bar 未执行；请检查 warmup_period 与所选回测区间")
    log(f"策略执行：on_bar 调用 {bar_calls[0]} 次，完成交易 {len(result.trades_df)} 笔")
    if not len(result.trades_df):
        log("提示：没有完成交易；请检查信号条件、订单提交及持仓状态")
    metrics = result.metrics_df["value"]
    output = {
        "created_at": datetime.now(timezone.utc).isoformat(), "symbol": "sh600000",
        "logs": logs,
        "flow": config["flow"], "code": (JOB / "strategy.py").read_text(encoding="utf-8"),
        "source": "AKShare stock_zh_a_hist_tx / Tencent", "adjust": "qfq",
        "data_sha256": hashlib.sha256((JOB / "quotes.csv").read_bytes()).hexdigest(),
        "start": data.date.min().date().isoformat(), "end": data.date.max().date().isoformat(),
        "metrics": {key: float(metrics[key]) for key in
                    ("total_return_pct", "max_drawdown_pct", "sharpe_ratio", "closed_trade_count", "end_market_value")},
        "bars": [{"date": row.date.date().isoformat(), "open": float(row.open),
                  "high": float(row.high), "low": float(row.low), "close": float(row.close),
                  "volume": float(row.volume)} for row in data.itertuples()],
        "equity": [{"date": stamp.date().isoformat(), "value": float(value)}
                   for stamp, value in result.equity_curve_daily.items()],
        "trades": [{"entry_date": row.entry_time.date().isoformat(),
                    "exit_date": row.exit_time.date().isoformat(), "entry_price": float(row.entry_price),
                    "exit_price": float(row.exit_price), "quantity": float(row.quantity),
                    "net_pnl": float(row.net_pnl), "commission": float(row.commission)}
                   for row in result.trades_df.itertuples()],
        "warning": "教学回测：当前行情未提供停牌状态和涨跌停价，未模拟排队成交。",
    }
    print("@@RESULT@@" + json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    main()
