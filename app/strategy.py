"""Validated visual rules and their AKQuant representation."""

from pydantic import BaseModel, Field, model_validator


class Rules(BaseModel):
    short_window: int = Field(default=5, ge=2, le=100)
    long_window: int = Field(default=20, ge=3, le=250)
    target_percent: float = Field(default=0.95, gt=0, le=1)

    @model_validator(mode="after")
    def check_windows(self):
        if self.short_window >= self.long_window:
            raise ValueError("短周期必须小于长周期")
        return self


def render_code(rules: Rules) -> str:
    return f'''from akquant import Bar, Strategy


class GeneratedStrategy(Strategy):
    """收盘确认交叉信号，下一交易日开盘模拟成交。"""

    def __init__(self):
        super().__init__()
        self.warmup_period = {rules.long_window + 1}

    def on_bar(self, bar: Bar):
        closes = self.get_history(count={rules.long_window + 1}, symbol=bar.symbol, field="close")
        if len(closes) < {rules.long_window + 1}:
            return
        short_prev = closes[-{rules.short_window + 1}:-1].mean()
        long_prev = closes[-{rules.long_window + 1}:-1].mean()
        short_now = closes[-{rules.short_window}:].mean()
        long_now = closes[-{rules.long_window}:].mean()
        position = self.get_position(bar.symbol)
        if short_prev <= long_prev and short_now > long_now and position == 0:
            self.order_target_percent(symbol=bar.symbol, target_percent={rules.target_percent})
        elif short_prev >= long_prev and short_now < long_now and position > 0:
            self.order_target_percent(symbol=bar.symbol, target_percent=0)
'''
