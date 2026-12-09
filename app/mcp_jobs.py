"""Persistent, evidence-bound jobs using the two official MCP services."""

import asyncio
import csv
import hashlib
import json
import math
import re
import shutil
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from pathlib import Path

from app.engine import ROOT
from app.mcp_contract import McpResearchRequest, execution_method
from app.mcp_runtime import all_details, call_tool, mcp_server
from app.backtest_report import build_report
from app.agent import validate_research_code
from app import research_jobs

BASE = ROOT / "data" / "mcp-jobs"
CACHE = ROOT / "data" / "mcp-cache"
TOOLS_IMAGE = "stock-sel-aktools-mcp:0.1"
QUANT_IMAGE = "stock-sel-akquant-mcp:0.1"
POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mcp-job")
LOCK = threading.RLock()
COOLDOWN = {}


def _now():
    return datetime.now(timezone.utc).isoformat()


def _image_id(image):
    docker = shutil.which("docker")
    if not docker:
        raise RuntimeError("Docker CLI 不可用")
    result = subprocess.run([docker, "image", "inspect", "--format", "{{.Id}}", image],
                            capture_output=True, text=True, timeout=15)
    if result.returncode or not result.stdout.strip():
        raise RuntimeError(f"缺少 Docker 镜像 {image}；请按 README 构建")
    return result.stdout.strip()


def _file(job_id):
    if len(job_id) != 32 or any(c not in "0123456789abcdef" for c in job_id):
        return None
    return BASE / job_id / "job.json"


def get(job_id):
    path = _file(job_id)
    return json.loads(path.read_text(encoding="utf-8")) if path and path.is_file() else None


def artifact_path(job_id, filename):
    job = get(job_id)
    if not job or job["status"] != "completed":
        return None
    if not re.fullmatch(r"artifact_\d+\.(?:csv|json)", filename):
        return None
    item = next((item for item in job.get("artifacts", []) if item["file"] == filename), None)
    if not item:
        return None
    path = BASE / job_id / "output" / filename
    return path if path.is_file() and not path.is_symlink() and hashlib.sha256(path.read_bytes()).hexdigest() == item["sha256"] else None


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


def create(request: McpResearchRequest, plan=None):
    job_id = uuid.uuid4().hex
    job = {"id": job_id, "title": request.title or request.flow.title,
           "created_at": _now(), "status": "queued", "stage": "等待执行",
           "manifest": request.manifest.model_dump(mode="json"), "flow": request.flow.model_dump(mode="json"),
           "code": request.code, "plan_id": request.plan_id,
           "assumptions": (plan or {}).get("assumptions", []), "steps": (plan or {}).get("steps", []),
           "initial_cash": request.initial_cash, "refresh_data": request.refresh_data,
           "snapshots": [], "attempts": [], "logs": [], "artifacts": [], "report": None,
           "execution_method": execution_method(request.code)}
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
    job.pop("failed_requirement_id", None)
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
            if row.get("symbol") and row["symbol"] not in (requirement.symbol, requirement.symbol[2:]):
                raise ValueError(f"数据标的与请求不符：{row['symbol']}")
            for field in ("open", "high", "low", "close", "volume"):
                if field in requirement.required_fields:
                    try:
                        value = float(row[field])
                    except (TypeError, ValueError, KeyError) as exc:
                        raise ValueError(f"{day} 的 {field} 无效") from exc
                    if not math.isfinite(value) or value < 0 or (field != "volume" and value == 0):
                        raise ValueError(f"{day} 的 {field} 无效")
            if float(row["high"]) < max(float(row["open"]), float(row["close"])) or float(row["low"]) > min(float(row["open"]), float(row["close"])):
                raise ValueError(f"{day} 的 OHLC 价格关系无效")
        if not dates or dates != sorted(set(dates)):
            raise ValueError("日期缺失、重复或未排序")
        if len(dates) < 2 or any((datetime.fromisoformat(b).date() - datetime.fromisoformat(a).date()).days > 20
                                 for a, b in zip(dates, dates[1:])):
            raise ValueError("日线存在过长缺口或样本不足")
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


def _combined_dataset(work, requirements, snapshots):
    """Build a deterministic multi-symbol OHLCV file from verified snapshots."""
    names = ("date", "open", "high", "low", "close", "volume", "symbol")
    rows = []
    by_id = {snapshot["requirement_id"]: snapshot for snapshot in snapshots}
    if len(by_id) != len(snapshots) or set(by_id) != {item.id for item in requirements}:
        raise ValueError("组合数据快照与需求项不一致")
    for requirement in requirements:
        snapshot = by_id[requirement.id]
        source = work / snapshot["file"]
        if hashlib.sha256(source.read_bytes()).hexdigest() != snapshot["sha256"]:
            raise ValueError(f"快照校验失败：{requirement.id}")
        with source.open(encoding="utf-8-sig", newline="") as handle:
            for original in csv.DictReader(handle):
                rows.append({**{key: original[key] for key in names[:-1]}, "symbol": requirement.symbol})
    rows.sort(key=lambda row: (row["date"], row["symbol"]))
    target = work / "combined.csv"
    with target.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=names)
        writer.writeheader()
        writer.writerows(rows)
    return {"file": target.name, "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
            "rows": len(rows), "symbols": sorted({item.symbol for item in requirements})}


def _verify_python_report(report_input, artifacts, output, initial_cash):
    """Reconcile model/code supplied report fields with independently saved raw artifacts."""
    stated_cash = report_input.get("execution", {}).get("initial_cash")
    if stated_cash is None or abs(float(stated_cash) - initial_cash) > 0.001:
        raise ValueError("报告初始资金与本次确认参数不一致")
    by_name = {item["name"]: item for item in artifacts}
    if "equity" not in by_name:
        raise ValueError("缺少可复核的原始权益产物")
    with (output / by_name["equity"]["file"]).open(encoding="utf-8-sig", newline="") as handle:
        source_equity = list(csv.DictReader(handle))
    reported_equity = report_input.get("equity", [])
    if len(source_equity) != len(reported_equity):
        raise ValueError("报告权益与原始产物行数不一致")
    for raw, reported in zip(source_equity, reported_equity):
        date = (raw.get("timestamp") or raw.get("date") or "")[:10]
        if date != str(reported.get("date"))[:10] or abs(float(raw["equity"]) - float(reported["value"])) > 0.001:
            raise ValueError("报告权益与原始产物数值不一致")
    if "trades" in by_name and report_input.get("trades") is not None:
        with (output / by_name["trades"]["file"]).open(encoding="utf-8-sig", newline="") as handle:
            source_trades = list(csv.DictReader(handle))
        reported_trades = report_input["trades"]
        if len(source_trades) != len(reported_trades):
            raise ValueError("报告交易与原始产物行数不一致")
        for raw, reported in zip(source_trades, reported_trades):
            if raw["symbol"] != reported.get("symbol") or abs(float(raw["net_pnl"]) - float(reported["net_pnl"])) > 0.001:
                raise ValueError("报告交易与原始产物不一致")
    if "metrics" in by_name:
        with (output / by_name["metrics"]["file"]).open(encoding="utf-8-sig", newline="") as handle:
            metrics = {row["name"]: row["value"] for row in csv.DictReader(handle)}
        if "total_return_pct" in metrics:
            observed = (float(reported_equity[-1]["value"]) / float(reported_equity[0]["value"]) - 1) * 100
            if abs(float(metrics["total_return_pct"]) - observed) > 0.001:
                raise ValueError("报告累计收益与原始指标产物不一致")


def _execute_python(job, request, work, base):
    """Run advanced, confirmed run(datasets) research in the existing offline API sandbox."""
    _step(job, "执行隔离 Python API")
    validate_research_code(request.code, request.flow)
    output = base / "output"
    output.mkdir(exist_ok=True)
    (work / "manifest.json").write_text(request.manifest.model_dump_json(), encoding="utf-8")
    worker_snapshots = [{"id": snap["requirement_id"], "kind": "dataframe_csv",
                         "file": snap["file"], "shape": [snap["quality"]["rows"]]}
                        for snap in job["snapshots"]]
    (work / "snapshots.json").write_text(json.dumps(worker_snapshots, ensure_ascii=False), encoding="utf-8")
    (work / "config.json").write_text(json.dumps({"initial_cash": request.initial_cash,
                                                  "broker_profile": "cn_stock_standard"}), encoding="utf-8")
    (work / "research.py").write_text(request.code, encoding="utf-8")
    code_sha = hashlib.sha256((work / "research.py").read_bytes()).hexdigest()
    job["code_sha256"] = code_sha
    _save(job)
    result = research_jobs._container(None, job["versions"]["research_image_id"], work, output, "none", 300)
    if hashlib.sha256((work / "research.py").read_bytes()).hexdigest() != code_sha:
        raise RuntimeError("研究代码版本发生改变")
    for snap in job["snapshots"]:
        if hashlib.sha256((work / snap["file"]).read_bytes()).hexdigest() != snap["sha256"]:
            raise RuntimeError("固定数据快照发生改变")
    artifacts = []
    for item in result["artifacts"]:
        if not re.fullmatch(r"artifact_\d+\.(?:csv|json)", item.get("file", "")):
            raise RuntimeError("研究容器返回了非法产物文件名")
        path = output / item["file"]
        if path.is_symlink() or not path.is_file():
            raise RuntimeError("研究产物缺失：" + item["file"])
        artifacts.append({**item, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    job["artifacts"] = artifacts
    job["worker_versions"] = result["versions"]
    job["dataset"] = {"rows": sum(snap["quality"]["rows"] for snap in job["snapshots"]),
                      "symbols": [item.symbol for item in request.manifest.requirements]}
    report_input = result.get("report_input")
    if report_input is not None:
        job["backtest"] = {"status": "ok", "method": "隔离 Python API"}
        job["details"] = {"equity": {"rows": report_input.get("equity", [])},
                          "trades": {"rows": report_input.get("trades", [])}}
        _step(job, "生成报告")
        try:
            _verify_python_report(report_input, artifacts, output, request.initial_cash)
            job["report"] = build_report(report_input, title=job["title"], run_id=job["id"],
                                         snapshots=job["snapshots"])
        except Exception as exc:
            job["report_error"] = f"{type(exc).__name__}: {exc}"[:1000]
    elif result.get("report_input_error"):
        job["report_error"] = result["report_input_error"]
    elif "run_backtest" in request.code:
        job["report_error"] = "回测代码未返回 __backtest_report__；原始产物仍可查看"
    job.update(status="completed", stage="已完成")
    _save(job)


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
    async with mcp_server(job["versions"]["aktools_image_id"], network="bridge", mounts=[(shared, "/shared", False)]) as session:
        search = await call_tool(session, "search_interfaces", {"keyword": "A股 日线"})
        discovered = [item for item in search.get("items", [])
                      if re.fullmatch(r"stock_zh_a_hist_[a-z]+", item.get("name", ""))
                      and "东方财富" not in item.get("source", "")]
        discovered.sort(key=lambda item: 0 if "腾讯" in item.get("source", "") else 1)
        if not discovered:
            raise RuntimeError("AKTools 未发现非东方财富 push2 的沪深 A 股日线接口")
        for item in discovered:
            name = item["name"]
            attempt = {"requirement_id": requirement.id, "interface": name, "started_at": _now()}
            try:
                if time.monotonic() < COOLDOWN.get(name, 0):
                    raise RuntimeError("来源正在限流冷却，暂不重复请求")
                description = await call_tool(session, "describe_interface", {"name": name})
                parameters = {p["name"]: p for p in description.get("params", [])}
                if not {"symbol", "start_date", "end_date", "adjust"}.issubset(parameters):
                    raise ValueError("接口缺少语义数据需求所需参数")
                if requirement.adjustment and requirement.adjustment not in parameters["adjust"].get("description", ""):
                    raise ValueError("接口无法证明请求的复权口径")
                if description.get("rate_limit") == "eastmoney_push2":
                    raise ValueError("东方财富 push2 限流接口已跳过")
                outputs = {col["name"]: col for col in description.get("outputs", [])}
                if not set(requirement.required_fields).issubset(outputs):
                    raise ValueError("接口返回字段不能满足需求")
                if "股" not in outputs.get("volume", {}).get("desc", ""):
                    raise ValueError("接口成交量单位不是股")
                params = {"symbol": requirement.symbol, "start_date": requirement.start.strftime("%Y%m%d"),
                          "end_date": requirement.end.strftime("%Y%m%d"), "adjust": requirement.adjustment}
                if "period" in parameters:
                    params["period"] = "daily"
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
                if saved.get("name") != name:
                    raise ValueError("MCP 返回接口与发现接口不一致")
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
                            "description": str(description.get("title", ""))[:200],
                            "validation": {"symbol": "参数与文件字段", "frequency": "日线目录与日期缺口",
                                           "adjustment": "官方参数说明与请求值", "volume_unit": "股"}}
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
    state = base / "quant-state"
    shared.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    state.mkdir(parents=True, exist_ok=True)
    (work / ".akquant-mcp").mkdir(exist_ok=True)
    if not job.get("versions"):
        _step(job, "检查 MCP 镜像")
        job["versions"] = {"aktools_image_id": _image_id(TOOLS_IMAGE),
                           "akquant_image_id": _image_id(QUANT_IMAGE) if job["execution_method"] == "AKQuant MCP" else None,
                           "research_image_id": _image_id(research_jobs.RESEARCH) if job["execution_method"] == "隔离 Python API" else None,
                           "aktools": "0.1.13", "akshare": "1.20.76",
                           "akquant": "0.4.18", "mcp_sdk": "2.3.0"}
        _save(job)
    _step(job, "采集数据")
    for item in request.manifest.requirements:
        previous = next((s for s in job["snapshots"] if s["requirement_id"] == item.id), None)
        if previous:
            target = work / previous["file"]
            if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == previous["sha256"]:
                continue
            job["snapshots"].remove(previous)
            _save(job)
        try:
            await _collect(job, item, shared, work)
        except Exception as exc:
            job["failed_requirement_id"] = item.id
            if not any(a["requirement_id"] == item.id and a["status"] == "failed" for a in job["attempts"]):
                job["attempts"].append({"requirement_id": item.id, "interface": "需求校验",
                                        "status": "failed", "kind": "quality", "error": str(exc)[:700],
                                        "started_at": _now()})
            _save(job)
            raise
    if len(request.manifest.requirements) > 1 and job["execution_method"] == "AKQuant MCP":
        job["combined_dataset"] = _combined_dataset(work, request.manifest.requirements, job["snapshots"])
        _save(job)
    if job["execution_method"] == "隔离 Python API":
        _execute_python(job, request, work, base)
        return
    (work / "strategy.py").write_text(request.code, encoding="utf-8")
    code_sha = hashlib.sha256((work / "strategy.py").read_bytes()).hexdigest()
    job["code_sha256"] = code_sha
    _step(job, "检查策略")
    async with mcp_server(job["versions"]["akquant_image_id"], network="none",
                          mounts=[(work, "/job", True), (state, "/job/.akquant-mcp", False)]) as session:
        checked = await call_tool(session, "check_strategy", {"path": "strategy.py"})
        job["check"] = checked
        _save(job)
        if not checked.get("ok"):
            raise ValueError("策略检查失败：" + json.dumps(checked.get("diagnostics"), ensure_ascii=False)[:1000])
        req = request.manifest.requirements[0]
        _step(job, "准备回测数据")
        if job.get("combined_dataset"):
            expected = job["combined_dataset"]
            spec = {"source": "file", "path": expected["file"]}
        else:
            snap = job["snapshots"][0]
            expected = {"rows": snap["quality"]["rows"], "symbols": [req.symbol]}
            spec = {"source": "file", "path": snap["file"], "symbol": req.symbol}
        dataset = await call_tool(session, "prepare_data", {"spec": spec})
        if dataset.get("rows") != expected["rows"] or sorted(dataset.get("symbols", [])) != expected["symbols"]:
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
            try:
                details[section] = await all_details(session, backtest["run_id"], section)
            except Exception as exc:
                job.setdefault("detail_errors", {})[section] = f"{type(exc).__name__}: {exc}"[:1000]
        job["details"] = details
        _save(job)
    _step(job, "校验固定产物")
    if hashlib.sha256((work / "strategy.py").read_bytes()).hexdigest() != code_sha:
        raise RuntimeError("研究容器修改了已确认策略代码")
    for snap in job["snapshots"]:
        if hashlib.sha256((work / snap["file"]).read_bytes()).hexdigest() != snap["sha256"]:
            raise RuntimeError("研究容器修改了固定数据快照")
    if job.get("combined_dataset"):
        combined = job["combined_dataset"]
        if hashlib.sha256((work / combined["file"]).read_bytes()).hexdigest() != combined["sha256"]:
            raise RuntimeError("研究容器修改了组合数据快照")
    _step(job, "生成报告")
    try:
        equity = [{"date": str(row.get("date") or row.get("timestamp") or row.get("datetime") or row.get("time"))[:10],
                   "value": row.get("equity") or row.get("total_equity") or row.get("value")}
                  for row in job["details"].get("equity", {}).get("rows", [])]
        report_input = {"schema_version": 1, "strategy": request.flow.summary,
                        "execution": {"initial_cash": request.initial_cash,
                                      "broker_profile": "cn_stock_standard", "method": "AKQuant MCP"},
                        "equity": equity,
                        "trades": job["details"].get("trades", {}).get("rows"),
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
