---
name: akquant-strategy
description: 为本项目编写或修改 AKQuant 0.4.18 研究任务和策略，核对 AKShare 数据清单、代码接口与试运行结果。仅用于研究代码，不用于投资建议。
---

# AKShare 与 AKQuant 研究代码

以用户确认的规则流程、数据清单和当前编辑器代码为依据。流程图只表达意图，不限定指标或策略形态。用户修改过代码后，以当前代码为执行依据。

## 编写前

1. 核对 `requirements.txt` 中的 AKShare 和 AKQuant 版本。当前固定 `akshare==1.20.74`、`akquant==0.4.18`。
2. 对每个数据源核对当前安装版本的函数是否存在，使用 `inspect.signature` 核对参数。采集结果保留原始字段；代码中明确写出需要的列映射、日期排序、去重和缺失值处理。
3. 逐条核对规则所需字段、频率、标的、时间范围和复权口径。缺少关键数据时说明，不能悄悄替换来源。
4. 根据任务需要查阅已安装 AKQuant 的签名、文档字符串和示例。不要把旧单股日线入口的限制误认为 AKQuant 的通用限制。

## 代码约定

- 通用任务定义 `run(datasets)`。`datasets` 以数据清单中 `source.id` 为键，值是 AKShare 原始 DataFrame 或 JSON 值；返回具名产物字典。DataFrame、Series、JSON 值会保存并在页面展示或下载。
- 可以使用当前 AKQuant 版本支持的单标的、多标的、组合、参数优化或分析接口。每个返回产物应让用户看出实际运行了什么；回测宜返回指标表、资金曲线、交易表。
- 当前 `BacktestResult` 使用 `metrics_df`、`trades_df`、`equity_curve_daily` 提取可展示产物。不要直接返回 `metrics` 包装器或 `trades` 对象列表。输入行情应设置真实 `symbol` 列，避免交易标的成为默认的 `BENCHMARK`。
- A 股日线策略使用 `Strategy.on_bar(self, bar)`，明确 `bar.symbol` 和订单方法参数。若规则要求收盘后信号、次日开盘成交，在 `run_backtest` 里设置 `fill_policy=NextOpen()`，核对 `broker_profile="cn_stock_standard"` 及费用、T+1、整数手等假设。其它市场或频率须根据用户要求单独选择成交模型。
- 当前版本 `self.get_position(bar.symbol)` 返回 `float` 持仓数量。不要将 `self.position` 当数字比较，也不要使用 `self.position.quantity` 或 `self.position.holding`。下单可用 `self.order_target_percent(symbol=bar.symbol, target_percent=0.4)`。
- `get_history` 是否包含当前 Bar，应以小样本核对；交叉信号要比较前后两根，避免未来数据泄漏。
- 不能声称已模拟数据中没有的涨跌停、停牌、排队撮合或成本细节。
- 研究代码在无网络容器中运行；数据采集单独在联网容器进行。代码不得自行联网、访问主机文件、环境密钥或未声明数据。

## 交付检查

先做语法检查，然后用确认的数据清单试采集、核对字段和覆盖范围，最后在隔离容器中运行代码。分析日志、回测交易数量和产物；失败时修复并重试。Docker 不可用时明确提示环境问题，不能把未运行代码说成通过验证。

旧单股示例见 `app/strategy.py` 与 `app/container_worker.py`；通用执行协议见 `app/research_contract.py`、`app/research_worker.py`。接口签名以当前安装版本为准。
