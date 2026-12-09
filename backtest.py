"""Backtest a 5/20-day moving-average crossover on 600000.SH."""

from pathlib import Path

import akquant as aq
import akshare as ak
import pandas as pd
from akquant import Bar, Strategy


SYMBOL = "sh600000"
START_DATE = "20240101"
END_DATE = "20261208"
DATA_FILE = Path(__file__).parent / "data" / f"{SYMBOL}_qfq_{START_DATE}_{END_DATE}.csv"
REPORT_FILE = Path(__file__).parent / "backtest_report.html"


class DualMovingAverage(Strategy):
    def __init__(self) -> None:
        super().__init__()
        self.short_window = 5
        self.long_window = 20
        self.warmup_period = self.long_window + 1

    def on_bar(self, bar: Bar) -> None:
        closes = self.get_history(
            count=self.long_window + 1, symbol=bar.symbol, field="close"
        )
        if len(closes) < self.long_window + 1:
            return

        short_prev = closes[-self.short_window - 1 : -1].mean()
        long_prev = closes[-self.long_window - 1 : -1].mean()
        short_now = closes[-self.short_window :].mean()
        long_now = closes[-self.long_window :].mean()
        position = self.get_position(bar.symbol)

        if short_prev <= long_prev and short_now > long_now and position == 0:
            self.order_target_percent(symbol=bar.symbol, target_percent=0.95)
        elif short_prev >= long_prev and short_now < long_now and position > 0:
            self.order_target_percent(symbol=bar.symbol, target_percent=0.0)


def load_data() -> pd.DataFrame:
    if DATA_FILE.exists():
        data = pd.read_csv(DATA_FILE, parse_dates=["date"])
        print(f"使用缓存数据: {DATA_FILE}")
    else:
        data = ak.stock_zh_a_hist_tx(
            symbol=SYMBOL, start_date=START_DATE, end_date=END_DATE, adjust="qfq"
        )
        if data.empty:
            raise RuntimeError("历史行情接口返回了空数据")
        data["date"] = pd.to_datetime(data["date"])
        DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
        data.to_csv(DATA_FILE, index=False)
        print(f"已缓存历史数据: {DATA_FILE}")

    data = data.sort_values("date").drop_duplicates("date").copy()
    data["symbol"] = SYMBOL
    if len(data) < 21:
        raise RuntimeError("历史数据不足 21 根 K 线")
    return data


def main() -> None:
    data = load_data()
    print(f"回测 {SYMBOL}: {data['date'].min():%Y-%m-%d} 至 {data['date'].max():%Y-%m-%d}, {len(data)} 根日线")
    result = aq.run_backtest(
        strategy=DualMovingAverage,
        data=data,
        initial_cash=100_000,
        commission_rate=0.0003,
        stamp_tax_rate=0.0005,
        lot_size=100,
    )
    print(result)
    result.viz.report(
        title=f"浦发银行 5/20 日双均线回测 ({data['date'].min():%Y-%m-%d} 至 {data['date'].max():%Y-%m-%d})",
        filename=str(REPORT_FILE),
        show=False,
        market_data=data,
        plot_symbol=SYMBOL,
        include_trade_kline=True,
        curve_freq="D",
    )
    print(f"交互式报告: {REPORT_FILE}")


if __name__ == "__main__":
    main()
