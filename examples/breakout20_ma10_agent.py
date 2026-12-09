from akquant import Strategy

class Breakout20SellMA10(Strategy):
    """
    20日突破买入与10日均线卖出策略
    - 买入信号：收盘价 > 前20日最高价（不含当日），且空仓时，下一交易日开盘买入全仓
    - 卖出信号：收盘价 < 10日均线（含当日），且持仓时，下一交易日开盘卖出全部持仓
    信号在收盘后确认，执行器统一使用 NextOpen() 在次日开盘撮合
    """

    def __init__(self):
        super().__init__()
        self.warmup_period = 21

    def on_bar(self, bar):
        symbol = bar.symbol

        # 获取至少21根日线数据（含当前bar）
        closes = self.get_history(count=21, symbol=symbol, field='close')
        highs = self.get_history(count=21, symbol=symbol, field='high')

        if len(closes) < 21 or len(highs) < 21:
            return

        # 前20日最高价（不含当日）：取 recent_highs 的索引 -21:-1 的最高值
        high_20_prev = max(highs[-21:-1])

        # 10日均线（含当日）：最近10根收盘价的均值
        ma10 = sum(closes[-10:]) / 10.0

        current_close = closes[-1]

        # 获取当前持仓数量（0表示空仓）
        position = self.get_position(symbol)

        if position == 0:  # 空仓
            if current_close > high_20_prev:
                # 全仓买入，下一交易日开盘成交
                self.order_target_percent(symbol=symbol, target_percent=1.0)
        else:  # 持仓
            if current_close < ma10:
                # 清仓卖出，下一交易日开盘成交
                self.order_target_percent(symbol=symbol, target_percent=0.0)
