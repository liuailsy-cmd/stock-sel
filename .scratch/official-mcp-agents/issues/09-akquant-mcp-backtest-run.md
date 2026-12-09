# 09: 回测 Agent 使用 AKQuant MCP

**What to build:** 用户提交已检查的类式策略后，回测 Agent 用固定快照运行 AKQuant MCP 回测，并在任务页展示可重开的指标、权益、交易和结构化错误。

**Blocked by:** 01 双 MCP 隔离试运行；04 AKTools MCP 采集并固定数据快照；08 策略编写 Agent 使用 AKQuant MCP。

**Status:** ready-for-agent

验收标准：

- [ ] 回测使用真实标的、保存的策略版本、快照和成交费用参数；结果与错误绑定该次任务运行。
- [ ] AKQuant MCP 的数据准备、运行与明细读取均在无网络受限环境完成；重开任务不触发重跑。
- [ ] 超出官方 MCP 能力的已确认研究任务继续使用隔离 Python API，页面标明执行方式，两条路径输出一致的任务产物契约。
