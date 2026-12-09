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
    config = datasets["__config__"]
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
                             initial_cash=config["initial_cash"], broker_profile=config["broker_profile"],
                             fill_policy=NextOpen())
    report_equity = [{"date": str(day)[:10], "value": float(value)}
                     for day, value in result.equity_curve_daily.items()]
    report_trades = [{"symbol": str(row["symbol"]), "entry_time": str(row["entry_time"]),
                      "exit_time": str(row["exit_time"]), "quantity": float(row["quantity"]),
                      "entry_price": float(row["entry_price"]), "exit_price": float(row["exit_price"]),
                      "side": str(row["side"]), "net_pnl": float(row["net_pnl"])}
                     for _, row in result.trades_df.iterrows() if pd.notna(row["net_pnl"])]
    return {"metrics": result.metrics_df, "equity": result.equity_curve_daily,
            "trades": result.trades_df,
            "coverage": [{"source": source, "rows": len(datasets[source])}
                         for source in ("pufa", "pingan")],
            "__backtest_report__": {"schema_version": 1, "strategy": "两标的趋势策略",
                                    "currency": "CNY", "adjustment": "qfq",
                                    "execution": {"initial_cash": config["initial_cash"],
                                                  "broker_profile": config["broker_profile"],
                                                  "fill_policy": "NextOpen"},
                                    "equity": report_equity, "trades": report_trades}}
