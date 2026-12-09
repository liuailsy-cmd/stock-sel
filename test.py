"""Fetch a snapshot of A-share market quotes with AKShare."""

import akshare as ak


def main() -> None:
    quotes = ak.stock_zh_a_spot_tx()
    if quotes.empty:
        raise RuntimeError("行情接口返回了空数据")

    columns = ("code", "name", "zxj", "zdf", "volume")
    missing = set(columns) - set(quotes.columns)
    if missing:
        raise RuntimeError(f"行情数据缺少字段: {', '.join(sorted(missing))}")
    print(f"获取到 {len(quotes)} 条 A 股行情")
    preview = quotes.loc[:, list(columns)].head(10).rename(
        columns={
            "code": "代码",
            "name": "名称",
            "zxj": "最新价",
            "zdf": "涨跌幅(%)",
            "volume": "成交量",
        }
    )
    print(preview.to_string(index=False))


if __name__ == "__main__":
    main()
