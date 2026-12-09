"""Example of the general run(datasets) contract with two AKShare sources."""

import akquant as aq
import pandas as pd
from akquant.backtest.fill_mode import NextOpen


class TwoStockTrend(aq.Strategy):
    def __init__(self):
        super().__init__()
        self.warmup_period = 21

    def on_bar(self, bar):
        closes = self.get_history(count=20, symbol=bar.symbol, field="close")
        if len(closes) < 20:
            return
        target = 0.4 if closes[-1] > closes.mean() else 0.0
        self.order_target_percent(symbol=bar.symbol, target_percent=target)


def run(datasets):
    frames = []
    for source_id, symbol in (("pufa", "sh600000"), ("pingan", "sz000001")):
        frame = datasets[source_id].copy()
        frame.columns = [str(column).lower() for column in frame.columns]
        required = {"date", "open", "high", "low", "close", "volume"}
        missing = required - set(frame.columns)
        if missing:
            raise ValueError(f"{source_id} 缺少字段：{sorted(missing)}")
        frame["date"] = pd.to_datetime(frame["date"])
        frame["symbol"] = symbol
        frames.append(frame)
    data = pd.concat(frames, ignore_index=True).sort_values(["date", "symbol"])
    result = aq.run_backtest(strategy=TwoStockTrend, data=data,
                             initial_cash=100_000, broker_profile="cn_stock_standard",
                             fill_policy=NextOpen())
    return {"metrics": result.metrics_df, "equity": result.equity_curve_daily,
            "trades": result.trades_df,
            "coverage": [{"source": source, "rows": len(datasets[source])}
                         for source in ("pufa", "pingan")]}
