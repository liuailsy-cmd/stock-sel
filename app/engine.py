"""Trusted template backtests; custom code requires a separate sandbox worker."""

from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

import akquant as aq
import pandas as pd
from akquant.backtest.fill_mode import NextOpen

from app.strategy import Rules
from app.strategy import render_code

ROOT = Path(__file__).resolve().parents[1]
DATA_FILE = ROOT / "data" / "sh600000_qfq_20240101_20261208.csv"


def load_quotes(start: str, end: str) -> pd.DataFrame:
    data = pd.read_csv(DATA_FILE, parse_dates=["date"])
    data = data.loc[(data.date >= start) & (data.date <= end)].copy()
    data = data.sort_values("date").drop_duplicates("date")
    if len(data) < 30:
        raise ValueError("所选区间少于 30 根日线")
    data["symbol"] = "sh600000"
    return data


def run_template(rules: Rules, start: str, end: str) -> dict:
    data = load_quotes(start, end)

    class TemplateStrategy(aq.Strategy):
        def __init__(self):
            super().__init__()
            self.warmup_period = rules.long_window + 1

        def on_bar(self, bar):
            closes = self.get_history(rules.long_window + 1, bar.symbol, "close")
            if len(closes) < rules.long_window + 1:
                return
            short_prev = closes[-rules.short_window - 1 : -1].mean()
            long_prev = closes[-rules.long_window - 1 : -1].mean()
            short_now = closes[-rules.short_window :].mean()
            long_now = closes[-rules.long_window :].mean()
            position = self.get_position(bar.symbol)
            if short_prev <= long_prev and short_now > long_now and position == 0:
                self.order_target_percent(bar.symbol, rules.target_percent)
            elif short_prev >= long_prev and short_now < long_now and position > 0:
                self.order_target_percent(bar.symbol, 0)

    result = aq.run_backtest(
        strategy=TemplateStrategy,
        data=data,
        initial_cash=100_000,
        broker_profile="cn_stock_standard",
        fill_policy=NextOpen(),
    )
    metrics = result.metrics_df["value"]
    trades = result.trades_df
    equity = result.equity_curve_daily
    return {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "symbol": "sh600000",
        "rules": rules.model_dump(),
        "code": render_code(rules),
        "source": "AKShare stock_zh_a_hist_tx / Tencent",
        "adjust": "qfq",
        "data_file": DATA_FILE.name,
        "data_sha256": sha256(DATA_FILE.read_bytes()).hexdigest(),
        "execution": {"fill_policy": "NextOpen", "broker_profile": "cn_stock_standard", "initial_cash": 100000},
        "start": data.date.min().date().isoformat(),
        "end": data.date.max().date().isoformat(),
        "metrics": {
            key: float(metrics[key])
            for key in ("total_return_pct", "max_drawdown_pct", "sharpe_ratio", "closed_trade_count", "end_market_value")
        },
        "bars": [
            {"date": row.date.date().isoformat(), "open": float(row.open), "high": float(row.high),
             "low": float(row.low), "close": float(row.close), "volume": float(row.volume)}
            for row in data.itertuples()
        ],
        "equity": [
            {"date": stamp.date().isoformat(), "value": float(value)}
            for stamp, value in equity.items()
        ],
        "trades": [
            {"entry_date": row.entry_time.date().isoformat(), "exit_date": row.exit_time.date().isoformat(),
             "entry_price": float(row.entry_price), "exit_price": float(row.exit_price),
             "quantity": float(row.quantity), "net_pnl": float(row.net_pnl),
             "commission": float(row.commission)}
            for row in trades.itertuples()
        ],
        "warning": "教学回测：当前行情未提供停牌状态和涨跌停价，未模拟排队成交。",
    }
