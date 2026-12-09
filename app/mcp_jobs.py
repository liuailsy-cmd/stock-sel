"""Persistent, evidence-bound jobs using the two official MCP services."""

import asyncio
import csv
import hashlib
import json
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from pathlib import Path

from app.engine import ROOT
from app.mcp_contract import McpResearchRequest
from app.mcp_runtime import all_details, call_tool, mcp_server
from app.backtest_report import build_report

BASE = ROOT / "data" / "mcp-jobs"
CACHE = ROOT / "data" / "mcp-cache"
TOOLS_IMAGE = "stock-sel-aktools-mcp:0.1"
QUANT_IMAGE = "stock-sel-akquant-mcp:0.1"
POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mcp-job")
LOCK = threading.RLock()
COOLDOWN = {}


def _now():
    return datetime.now(timezone.utc).isoformat()


def _file(job_id):
    if len(job_id) != 32 or any(c not in "0123456789abcdef" for c in job_id):
        return None
    return BASE / job_id / "job.json"


def get(job_id):
    path = _file(job_id)
    return json.loads(path.read_text(encoding="utf-8")) if path and path.is_file() else None


def _save(job):
    with LOCK:
        path = _file(job["id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        job["updated_at"] = _now()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)


def recent(limit=20):
    if not BASE.exists():
        return []
    jobs = [json.loads(p.read_text(encoding="utf-8")) for p in BASE.glob("*/job.json")]
    jobs.sort(key=lambda x: x["created_at"], reverse=True)
    return [{k: job[k] for k in ("id", "title", "status", "stage", "created_at")} for job in jobs[:limit]]


def create(request: McpResearchRequest):
    job_id = uuid.uuid4().hex
    job = {"id": job_id, "title": request.title or request.flow.title,
           "created_at": _now(), "status": "queued", "stage": "等待执行",
           "manifest": request.manifest.model_dump(mode="json"), "flow": request.flow.model_dump(mode="json"),
           "code": request.code, "initial_cash": request.initial_cash, "refresh_data": request.refresh_data,
           "snapshots": [], "attempts": [], "logs": [], "report": None,
           "execution_method": "AKQuant MCP"}
    _save(job)
    POOL.submit(_run, job_id)
    return get(job_id)


def resume(job_id):
    job = get(job_id)
    if not job:
        return None
    if job["status"] != "failed":
        raise ValueError("只有失败任务可以续跑")
    job.pop("error", None)
    job.pop("error_stage", None)
    job.update(status="queued", stage="等待续跑")
    _save(job)
    POOL.submit(_run, job_id)
    return get(job_id)


def recover_interrupted():
    for brief in recent(10000):
        if brief["status"] in ("queued", "running"):
            job = get(brief["id"])
            job.update(status="failed", stage="服务重启中断", error_stage=job["stage"],
                       error="服务重启中断了 MCP 任务；可用保存的规则与代码重新运行")
            _save(job)


def _step(job, stage, **changes):
    job.update(status="running", stage=stage, **changes)
    _save(job)


def _validate_csv(path, requirement):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        columns = reader.fieldnames or []
        missing = set(requirement.required_fields) - set(columns)
        if missing:
            raise ValueError("缺少必需字段：" + ", ".join(sorted(missing)))
        dates = []
        for row in reader:
            day = (row.get("date") or "")[:10]
            if day:
                dates.append(day)
            for field in ("open", "high", "low", "close", "volume"):
                if field in requirement.required_fields and (not row.get(field) or float(row[field]) < 0):
                    raise ValueError(f"{day} 的 {field} 无效")
        if not dates or dates != sorted(set(dates)):
            raise ValueError("日期缺失、重复或未排序")
        if datetime.fromisoformat(dates[0]).date() > requirement.start + timedelta(days=10) or datetime.fromisoformat(dates[-1]).date() < requirement.end - timedelta(days=10):
            raise ValueError(f"数据覆盖不足：{dates[0]} 至 {dates[-1]}")
        return {"rows": len(dates), "first": dates[0], "last": dates[-1], "fields": columns}


def _cache_key(requirement):
    payload = requirement.model_dump_json()
    return hashlib.sha256(payload.encode()).hexdigest()


def _from_cache(job, requirement, work):
    if job.get("refresh_data"):
        return None
    folder = CACHE / _cache_key(requirement)
    metadata = folder / "snapshot.json"
    source = folder / "data.csv"
    if not metadata.is_file() or not source.is_file() or source.is_symlink():
        return None
    try:
        saved = json.loads(metadata.read_text(encoding="utf-8"))
        if hashlib.sha256(source.read_bytes()).hexdigest() != saved.get("sha256"):
            return None
        if (datetime.now(timezone.utc) - datetime.fromisoformat(saved["collected_at"])).total_seconds() > 86400:
            return None
        quality = _validate_csv(source, requirement)
    except (ValueError, KeyError, TypeError, OSError):
        return None
    target = work / f"{requirement.id}.csv"
    shutil.copyfile(source, target)
    snapshot = {**saved, "requirement_id": requirement.id, "file": target.name,
                "quality": quality, "cache_hit": True}
    job["snapshots"].append(snapshot)
    job["attempts"].append({"requirement_id": requirement.id, "status": "cache_hit",
                            "interface": snapshot["interface"], "started_at": _now()})
    _save(job)
    return snapshot


def _store_cache(requirement, snapshot, source):
    folder = CACHE / _cache_key(requirement)
    folder.mkdir(parents=True, exist_ok=True)
    with LOCK:
        temporary_data = folder / (uuid.uuid4().hex + ".csv.tmp")
        shutil.copyfile(source, temporary_data)
        temporary_data.replace(folder / "data.csv")
        tmp = folder / (uuid.uuid4().hex + ".json.tmp")
        tmp.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
        tmp.replace(folder / "snapshot.json")


async def _collect(job, requirement, shared, work):
    cached = _from_cache(job, requirement, work)
    if cached:
        return cached
    if requirement.market != "A股" or requirement.data_type != "OHLCV" or requirement.frequency != "1d":
        raise ValueError("当前官方 MCP 采集仅支持 A股 OHLCV 日线")
    if requirement.adjustment not in ("qfq", "hfq", ""):
        raise ValueError("不支持的复权口径")
    if not (requirement.symbol.startswith("sh") or requirement.symbol.startswith("sz")):
        raise ValueError("标的须为 sh/sz 前缀代码")
    # Tencent is preferred because Eastmoney push2 throttled in this deployment.
    candidates = ["stock_zh_a_hist_tx", "stock_zh_a_hist_sina"]
    params = {"symbol": requirement.symbol, "start_date": requirement.start.strftime("%Y%m%d"),
              "end_date": requirement.end.strftime("%Y%m%d"), "adjust": requirement.adjustment}
    async with mcp_server(TOOLS_IMAGE, network="bridge", mounts=[(shared, "/shared", False)]) as session:
        search = await call_tool(session, "search_interfaces", {"keyword": "A股 日线"})
        for name in candidates:
            attempt = {"requirement_id": requirement.id, "interface": name, "started_at": _now()}
            try:
                if time.monotonic() < COOLDOWN.get(name, 0):
                    raise RuntimeError("来源正在限流冷却，暂不重复请求")
                description = await call_tool(session, "describe_interface", {"name": name})
                if name == "stock_zh_a_hist_sina":
                    # Its historic endpoint does not guarantee the requested adjustment.
                    if requirement.adjustment:
                        raise ValueError("新浪接口无法证明与请求的复权口径等价")
                try:
                    saved = await call_tool(session, "save_data", {"name": name, "params": params})
                except Exception as exc:
                    reason = str(exc).lower()
                    if any(word in reason for word in ("429", "限流", "rate limit", "too many requests")):
                        COOLDOWN[name] = time.monotonic() + 60
                        raise
                    if not any(word in reason for word in ("timeout", "timed out", "connection reset", "temporarily unavailable")):
                        raise
                    attempt["retries"] = 1
                    await asyncio.sleep(1)
                    saved = await call_tool(session, "save_data", {"name": name, "params": params})
                raw_path = Path(saved["path"])
                if raw_path.parent != Path("/shared"):
                    raise ValueError("MCP 返回了暂存目录之外的文件")
                source = shared / raw_path.name
                if source.is_symlink() or not source.is_file():
                    raise ValueError("MCP 未保存完整数据文件")
                quality = _validate_csv(source, requirement)
                if int(saved.get("total_rows", -1)) != quality["rows"]:
                    raise ValueError("MCP 行数与完整文件不一致")
                volume = next((col for col in saved.get("columns", []) if col.get("name") == "volume"), None)
                if volume is None or "股" not in volume.get("desc", ""):
                    raise ValueError("成交量单位无法确认为股")
                target = work / f"{requirement.id}.csv"
                shutil.copyfile(source, target)
                digest = hashlib.sha256(target.read_bytes()).hexdigest()
                snapshot = {"requirement_id": requirement.id, "file": target.name,
                            "sha256": digest, "collected_at": _now(), "source": saved.get("source"),
                            "interface": name, "parameters": params, "quality": quality,
                            "columns": saved.get("columns"), "discovery_total": search.get("total"),
                            "description": str(description.get("title", ""))[:200]}
                attempt.update(status="success", rows=quality["rows"])
                job["attempts"].append(attempt)
                job["snapshots"].append(snapshot)
                _save(job)
                try:
                    _store_cache(requirement, snapshot, target)
                except OSError as exc:
                    job["logs"].append("缓存写入失败，本次快照仍可使用：" + str(exc)[:300])
                    _save(job)
                return snapshot
            except Exception as exc:
                reason = str(exc).lower()
                kind = ("rate_limit" if any(w in reason for w in ("429", "限流", "rate limit")) else
                        "quality" if isinstance(exc, ValueError) else "source_error")
                attempt.update(status="failed", kind=kind, error=f"{type(exc).__name__}: {exc}"[-700:])
                job["attempts"].append(attempt)
                _save(job)
        reasons = "; ".join(f"{a['interface']}: {a['error']}" for a in job["attempts"]
                            if a["requirement_id"] == requirement.id and a["status"] == "failed")
        raise RuntimeError(f"{requirement.id} 所有合格数据来源均失败：{reasons}"[-1800:])


async def _execute(job):
    request = McpResearchRequest.model_validate(job)
    base = BASE / job["id"]
    shared, work = base / "shared", base / "work"
    shared.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    _step(job, "采集数据")
    for item in request.manifest.requirements:
        previous = next((s for s in job["snapshots"] if s["requirement_id"] == item.id), None)
        if previous:
            target = work / previous["file"]
            if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == previous["sha256"]:
                continue
            job["snapshots"].remove(previous)
            _save(job)
        await _collect(job, item, shared, work)
    (work / "strategy.py").write_text(request.code, encoding="utf-8")
    _step(job, "检查策略")
    async with mcp_server(QUANT_IMAGE, network="none", mounts=[(work, "/job", False)]) as session:
        checked = await call_tool(session, "check_strategy", {"path": "strategy.py"})
        job["check"] = checked
        _save(job)
        if not checked.get("ok"):
            raise ValueError("策略检查失败：" + json.dumps(checked.get("diagnostics"), ensure_ascii=False)[:1000])
        if len(job["snapshots"]) != 1:
            raise ValueError("当前 AKQuant MCP 回测仅支持单项数据；数据快照已保存")
        snap = job["snapshots"][0]
        req = request.manifest.requirements[0]
        _step(job, "准备回测数据")
        dataset = await call_tool(session, "prepare_data", {"spec": {"source": "file", "path": snap["file"], "symbol": req.symbol}})
        if dataset.get("rows") != snap["quality"]["rows"]:
            raise ValueError("AKQuant 读取行数与固定快照不一致")
        job["dataset"] = dataset
        _step(job, "运行回测")
        backtest = await call_tool(session, "run_backtest", {"path": "strategy.py", "dataset_id": dataset["dataset_id"],
                            "config": {"initial_cash": request.initial_cash, "broker_profile": "cn_stock_standard"}, "timeout_s": 90})
        job["backtest"] = backtest
        _save(job)
        if backtest.get("status") != "ok":
            raise RuntimeError("回测失败：" + json.dumps(backtest, ensure_ascii=False)[:1200])
        _step(job, "读取运行明细")
        details = {}
        for section in ("trades", "equity"):
            details[section] = await all_details(session, backtest["run_id"], section)
        job["details"] = details
        _save(job)
    _step(job, "生成报告")
    try:
        equity = [{"date": str(row.get("date") or row.get("timestamp") or row.get("datetime") or row.get("time"))[:10],
                   "value": row.get("equity") or row.get("total_equity") or row.get("value")}
                  for row in job["details"]["equity"]["rows"]]
        report_input = {"schema_version": 1, "equity": equity, "trades": job["details"]["trades"]["rows"],
                        "currency": "CNY", "adjustment": req.adjustment}
        job["report"] = build_report(report_input, title=job["title"], run_id=job["id"], snapshots=job["snapshots"])
    except Exception as exc:
        job["report_error"] = f"{type(exc).__name__}: {exc}"[:1000]
    job.update(status="completed", stage="已完成")
    _save(job)


def _run(job_id):
    job = get(job_id)
    try:
        asyncio.run(asyncio.wait_for(_execute(job), timeout=600))
    except Exception as exc:
        job.update(status="failed", error_stage=job.get("stage"), stage="执行失败",
                   error=f"{type(exc).__name__}: {exc}"[-2000:])
        _save(job)
