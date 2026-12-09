"""Local prototype API for model authored flows and isolated backtests."""

import ast
import json
import sqlite3
import uuid
import time
from contextlib import contextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.engine import ROOT
from app.agent import DEFAULT_MODEL, chat, clean_code, configured, propose_flow, propose_manifest, stream_code, stream_research_code, validate_research_code
from app.flow import Flow
from app.research_contract import DataManifest, ResearchRequest
from app import research_jobs, mcp_jobs
from app.mcp_contract import McpResearchRequest
from app.mcp_contract import SemanticManifest
from app import mcp_agents, mcp_plans
from app.sandbox import DockerUnavailable, ensure_runner_ready, run_isolated

DB_PATH = ROOT / "data" / "platform.sqlite3"
WEB = ROOT / "web"
app = FastAPI(title="策略实验室")
app.mount("/assets", StaticFiles(directory=WEB), name="assets")


@app.on_event("startup")
def recover_interrupted_jobs():
    research_jobs.mark_interrupted()
    mcp_jobs.recover_interrupted()


@contextmanager
def database():
    connection = sqlite3.connect(DB_PATH)
    connection.execute("""CREATE TABLE IF NOT EXISTS runs (
        id TEXT PRIMARY KEY, created_at TEXT NOT NULL, result TEXT NOT NULL
    )""")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


class BacktestRequest(BaseModel):
    flow: Flow
    code: str = Field(max_length=30000)
    start: str = "2024-01-02"
    end: str = "2026-12-07"


class AgentRequest(BaseModel):
    intent: str = Field(min_length=1, max_length=4000)
    flow: Flow
    current_code: str = Field(default="", max_length=30000)


class ResearchAgentRequest(BaseModel):
    intent: str = Field(min_length=1, max_length=4000)
    flow: Flow
    manifest: DataManifest
    current_code: str = Field(default="", max_length=60000)


class FlowRequest(BaseModel):
    messages: list[dict[str, str]] = Field(min_length=1, max_length=24)
    current_flow: Flow | None = None


class McpPlanRequest(BaseModel):
    intent: str = Field(min_length=1, max_length=4000)


class McpCodeRequest(BaseModel):
    plan_id: str
    flow: Flow
    manifest: SemanticManifest
    current_code: str = Field(default="", max_length=60000)


class McpDraftRequest(BaseModel):
    flow: Flow
    manifest: SemanticManifest
    assumptions: list[str] = Field(default_factory=list, max_length=20)
    steps: list[str] = Field(default_factory=list, max_length=20)


@app.get("/")
def home():
    return FileResponse(WEB / "mcp.html")


@app.get("/legacy")
def legacy_workspace():
    return FileResponse(WEB / "index.html")


@app.get("/mcp")
def mcp_workspace():
    return FileResponse(WEB / "mcp.html")


@app.get("/api/bootstrap")
def bootstrap():
    with database() as db:
        rows = db.execute("SELECT id, created_at FROM runs ORDER BY created_at DESC LIMIT 20").fetchall()
    return {"runs": [{"id": row[0], "created_at": row[1]} for row in rows],
            "research_jobs": research_jobs.recent(),
            "mcp_jobs": mcp_jobs.recent(),
            "data": {"symbol": "sh600000", "name": "浦发银行", "first": "2024-01-02", "last": "2026-12-07"},
            "agent_available": configured(),
            "agent_provider": "SiliconFlow",
            "agent_model": DEFAULT_MODEL,
            "mode": "local-prototype"}


@app.post("/api/agent/code")
def agent_code(request: AgentRequest):
    if not configured():
        raise HTTPException(503, "尚未配置 AGENT_MODEL 和 AGENT_API_KEY")
    try:
        ensure_runner_ready()
    except DockerUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc

    def events():
        previous_code = request.current_code
        repair_hint = ""
        for attempt in range(1, 4):
            yield "data: " + json.dumps({"reset": True, "status": f"第 {attempt} 次编写策略"}, ensure_ascii=False) + "\n\n"
            full_code = []
            try:
                intent = request.intent + repair_hint
                for kind, chunk in stream_code(intent, request.flow, previous_code):
                    if kind == "code":
                        full_code.append(chunk)
                    yield "data: " + json.dumps({kind: chunk}, ensure_ascii=False) + "\n\n"
                normalized = clean_code("".join(full_code))
                yield "data: " + json.dumps({"status": "语法检查通过，正在隔离容器中试运行…"}, ensure_ascii=False) + "\n\n"
                trial = run_isolated(normalized, request.flow, "2024-01-02", "2025-06-30")
                yield "data: " + json.dumps({"done": True, "code": normalized,
                                               "validation_logs": trial.get("logs", [])}, ensure_ascii=False) + "\n\n"
                return
            except DockerUnavailable as exc:
                yield "data: " + json.dumps({"error": str(exc)}, ensure_ascii=False) + "\n\n"
                return
            except Exception as exc:
                reason = f"{type(exc).__name__}: {exc}"[-3000:]
                if attempt == 3:
                    yield "data: " + json.dumps({"error": f"代码 Agent 连续 3 次验证失败：{reason}"}, ensure_ascii=False) + "\n\n"
                    return
                previous_code = "".join(full_code)
                repair_hint = f"\n上次生成的代码在语法检查或隔离试运行中失败：{reason}。请修复并输出完整策略代码。"
                yield "data: " + json.dumps({"status": f"验证失败，Agent 正在修复（{attempt}/2）：{reason[:180]}"}, ensure_ascii=False) + "\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")


@app.post("/api/agent/chat")
def agent_chat(request: FlowRequest):
    if not configured():
        raise HTTPException(503, "SiliconFlow 密钥未配置")
    messages = [item for item in request.messages if item.get("role") in ("user", "assistant") and isinstance(item.get("content"), str)]
    if not messages or messages[-1]["role"] != "user":
        raise HTTPException(400, "最后一条必须是用户消息")
    try:
        main = chat(messages, request.current_flow)
        if main["action"] == "draw":
            flow, drawing_reasoning = propose_flow(messages, request.current_flow)
            manifest = propose_manifest(messages, flow)
            return {**main, "flow": flow.model_dump(), "manifest": manifest.model_dump(),
                    "drawing_reasoning": drawing_reasoning}
        return main
    except Exception as exc:
        raise HTTPException(502, f"助手响应失败：{type(exc).__name__}: {exc}") from exc


@app.post("/api/agent/research-code")
def agent_research_code(request: ResearchAgentRequest):
    if not configured():
        raise HTTPException(503, "SiliconFlow 密钥未配置")
    try:
        research_jobs.ensure_ready()
    except DockerUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc

    def events():
        previous_code = request.current_code
        repair_hint = ""
        for attempt in range(1, 4):
            yield "data: " + json.dumps({"reset": True, "status": f"第 {attempt} 次编写研究任务"}, ensure_ascii=False) + "\n\n"
            chunks = []
            try:
                for kind, chunk in stream_research_code(request.intent + repair_hint, request.flow,
                                                        request.manifest, previous_code):
                    if kind == "code":
                        chunks.append(chunk)
                    yield "data: " + json.dumps({kind: chunk}, ensure_ascii=False) + "\n\n"
                code = clean_code("".join(chunks))
                validate_research_code(code, request.flow)
                yield "data: " + json.dumps({"status": "正在试采集并隔离执行研究任务…"}, ensure_ascii=False) + "\n\n"
                job = research_jobs.create(ResearchRequest(flow=request.flow, manifest=request.manifest, code=code))
                for _ in range(550):
                    time.sleep(1)
                    job = research_jobs.get(job["id"])
                    if job["status"] in ("completed", "failed"):
                        break
                    if _ % 5 == 0:
                        yield "data: " + json.dumps({"status": job["stage"], "trial_id": job["id"]}, ensure_ascii=False) + "\n\n"
                if job["status"] != "completed":
                    if job.get("error_stage") == "采集 AKShare 数据":
                        yield "data: " + json.dumps({"error": "数据源试采集失败，请修改数据清单后重试：" +
                                                       str(job.get("error") or "未知错误")[-1200:]}, ensure_ascii=False) + "\n\n"
                        return
                    raise RuntimeError(job.get("error") or "验证超时")
                if "run_backtest" in code and job.get("report_error"):
                    raise ValueError("回测报告验证失败：" + job["report_error"])
                yield "data: " + json.dumps({"done": True, "code": code, "trial_id": job["id"],
                                               "validation_logs": job["logs"]}, ensure_ascii=False) + "\n\n"
                return
            except Exception as exc:
                reason = f"{type(exc).__name__}: {exc}"[-3000:]
                if attempt == 3 or isinstance(exc, DockerUnavailable):
                    yield "data: " + json.dumps({"error": f"代码 Agent 验证失败：{reason}"}, ensure_ascii=False) + "\n\n"
                    return
                previous_code = "".join(chunks)
                repair_hint = "\n上次试运行失败：" + reason + "。修复后输出完整代码。"
                yield "data: " + json.dumps({"status": f"正在修复：{reason[:180]}"}, ensure_ascii=False) + "\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")


@app.post("/api/research/jobs", status_code=202)
def create_research_job(request: ResearchRequest):
    return research_jobs.create(request)


@app.get("/api/research/jobs")
def list_research_jobs():
    return research_jobs.recent()


@app.get("/api/mcp-pilot")
def get_mcp_pilot():
    path = ROOT / "data" / "mcp-smoke" / "result.json"
    if not path.is_file():
        raise HTTPException(404, "尚未运行双 MCP 示例任务")
    return json.loads(path.read_text(encoding="utf-8"))


@app.post("/api/mcp/jobs", status_code=202)
def create_mcp_job(request: McpResearchRequest):
    try:
        plan = mcp_plans.require_confirmed(request.plan_id, request.flow, request.manifest)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return mcp_jobs.create(request, plan)


@app.post("/api/mcp/plans", status_code=201)
def create_mcp_draft(request: McpDraftRequest):
    return mcp_plans.create(request.flow, request.manifest, request.assumptions, request.steps)


@app.get("/api/mcp/plans/{plan_id}")
def get_mcp_plan(plan_id: str):
    plan = mcp_plans.get(plan_id)
    if plan is None:
        raise HTTPException(404, "未找到规划版本")
    return plan


@app.post("/api/mcp/plans/{plan_id}/confirm")
def confirm_mcp_plan(plan_id: str):
    plan = mcp_plans.confirm(plan_id)
    if plan is None:
        raise HTTPException(404, "未找到规划版本")
    return plan


@app.post("/api/mcp/plan")
def create_mcp_plan(request: McpPlanRequest):
    try:
        return mcp_agents.plan(request.intent)
    except Exception as exc:
        raise HTTPException(502, f"规划失败：{type(exc).__name__}: {exc}") from exc


@app.post("/api/mcp/code")
def create_mcp_code(request: McpCodeRequest):
    try:
        mcp_plans.require_confirmed(request.plan_id, request.flow, request.manifest)
        result = mcp_agents.write_code(request.flow, request.manifest, request.current_code)
        return result if result["status"] == "ok" else JSONResponse(status_code=422, content=result)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, f"代码生成或检查失败：{type(exc).__name__}: {exc}") from exc


@app.get("/api/mcp/jobs")
def list_mcp_jobs():
    return mcp_jobs.recent()


@app.get("/api/mcp/jobs/{job_id}")
def get_mcp_job(job_id: str):
    job = mcp_jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "未找到 MCP 任务")
    return job


@app.get("/api/mcp/jobs/{job_id}/artifacts/{filename}")
def download_mcp_artifact(job_id: str, filename: str):
    path = mcp_jobs.artifact_path(job_id, filename)
    if path is None:
        raise HTTPException(404, "未找到任务产物")
    return FileResponse(path, filename=filename)


@app.post("/api/mcp/jobs/{job_id}/resume", status_code=202)
def resume_mcp_job(job_id: str):
    try:
        job = mcp_jobs.resume(job_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if job is None:
        raise HTTPException(404, "未找到 MCP 任务")
    return job


@app.get("/api/research/jobs/{job_id}")
def get_research_job(job_id: str):
    job = research_jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "未找到研究任务")
    return job


@app.get("/api/research/jobs/{job_id}/artifacts/{filename}")
def download_research_artifact(job_id: str, filename: str):
    path = research_jobs.artifact_path(job_id, filename)
    if path is None:
        raise HTTPException(404, "未找到任务产物")
    return FileResponse(path, filename=filename)


@app.post("/api/backtest")
def backtest(request: BacktestRequest):
    try:
        ast.parse(request.code)
    except SyntaxError as exc:
        raise HTTPException(400, f"代码语法错误，第 {exc.lineno} 行：{exc.msg}") from exc
    try:
        result = run_isolated(request.code, request.flow, request.start, request.end)
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    run_id = uuid.uuid4().hex
    result["id"] = run_id
    with database() as db:
        db.execute("INSERT INTO runs VALUES (?, ?, ?)", (run_id, result["created_at"], json.dumps(result, ensure_ascii=False)))
    return result


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    with database() as db:
        row = db.execute("SELECT result FROM runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "未找到回测记录")
    return json.loads(row[0])
