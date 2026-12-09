# 策略实验室（本地原型）

基于 AKShare、SiliconFlow 和 AKQuant 的对话式量化研究平台。用户描述规则或研究目标后，模型绘制流程并提出 AKShare 数据清单；确认后，代码 Agent 流式编写可编辑的 `run(datasets)` 研究代码，试采集并在隔离容器中验证。用户运行完整任务后可查看状态、日志、图表、表格和下载产物。

成功的回测运行还会生成绑定该次任务的回测报告，汇总收益、风险、交易、图表和后续验证建议；报告数据不足时保留原始任务产物。

## 启动

```powershell
uv pip install --python .venv\Scripts\python.exe -r requirements.txt
docker build -f Dockerfile.collector -t stock-sel-collector:0.1 .
docker build -f Dockerfile.research -t stock-sel-research:0.1 .
docker build -f Dockerfile.runner -t stock-sel-runner:0.1 .
.\.venv\Scripts\python.exe -m uvicorn app.server:app --host 127.0.0.1 --port 8000
```

打开 [http://127.0.0.1:8000](http://127.0.0.1:8000)。新建环境可先运行 `uv venv --python 3.15.2`。Docker Desktop 需处于运行状态。

SiliconFlow 密钥可用 `.\.venv\Scripts\python.exe -m app.configure_siliconflow` 写入当前 Windows 用户凭据管理器，也可设置 `SILICONFLOW_API_KEY`。默认模型为 `deepseek-ai/DeepSeek-V4-Flash`，可通过 `SILICONFLOW_MODEL` 更改。

## 研究任务

- 数据清单可声明多个当前版本的公开 AKShare 接口及参数。代码以数据源 ID 访问原始 DataFrame 或 JSON 数据；需要的列映射由代码显式完成。
- 采集容器联网，保存含来源、列名、采集时间、依赖版本和 SHA-256 的数据快照。研究容器关闭网络，只读取快照，执行 AKQuant 代码。
- `run(datasets)` 返回具名 DataFrame、Series 或 JSON 产物。页面显示表格和数值曲线；完整文件可下载。后台任务的进度与日志可在左侧重新打开，历史代码与数据清单可载入编辑器再次运行。
- 旧的单股浦发银行回测记录与逐日回放入口仍保留。

示例：`python -m scripts.smoke_research` 使用两只股票的腾讯日线试采集并运行 AKQuant 回测。`python -m scripts.replay_research <job-id>` 使用保存的代码和清单重新采集、运行。

当前为本地单用户原型，没有登录和用户隔离；联网采集容器的 Docker bridge 仍可访问局域网。不要把服务直接暴露到公网。涉及凭据、付费数据源或特殊文件接口需要单独设计与验证。详见 [产品方案](docs/product-design.md) 与 [Agent 技能](.agents/skills/akquant-strategy/SKILL.md)。
