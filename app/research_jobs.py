"""Persistent background jobs for collection and offline research execution."""

import hashlib
import json
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from queue import Empty, Queue

from app.engine import ROOT
from app.backtest_report import build_report
from app.research_contract import ResearchRequest
from app.sandbox import DockerUnavailable, docker_cli

BASE = ROOT / "data" / "research-jobs"
DB = ROOT / "data" / "platform.sqlite3"
COLLECTOR = "stock-sel-collector:0.1"
RESEARCH = "stock-sel-research:0.1"
POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="research")
LOCK = threading.Lock()


@contextmanager
def _connect():
    connection = sqlite3.connect(DB, timeout=30)
    connection.execute("""CREATE TABLE IF NOT EXISTS research_jobs (
        id TEXT PRIMARY KEY, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        status TEXT NOT NULL, stage TEXT NOT NULL, details TEXT NOT NULL
    )""")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _now():
    return datetime.now(timezone.utc).isoformat()


def _update(job_id, status, stage, **changes):
    with LOCK, _connect() as db:
        row = db.execute("SELECT details FROM research_jobs WHERE id=?", (job_id,)).fetchone()
        details = json.loads(row[0])
        details.update(changes)
        db.execute("UPDATE research_jobs SET updated_at=?,status=?,stage=?,details=? WHERE id=?",
                   (_now(), status, stage, json.dumps(details, ensure_ascii=False), job_id))


def _log(job_id, line):
    with LOCK, _connect() as db:
        row = db.execute("SELECT details FROM research_jobs WHERE id=?", (job_id,)).fetchone()
        details = json.loads(row[0])
        details.setdefault("logs", []).append(line[:2000])
        details["logs"] = details["logs"][-500:]
        db.execute("UPDATE research_jobs SET updated_at=?,details=? WHERE id=?",
                   (_now(), json.dumps(details, ensure_ascii=False), job_id))


def _docker_check(docker):
    try:
        proc = subprocess.run([docker, "info", "--format", "{{.ServerVersion}}"],
                              capture_output=True, text=True, timeout=12)
    except subprocess.TimeoutExpired as exc:
        raise DockerUnavailable("Docker 引擎未响应") from exc
    if proc.returncode:
        raise DockerUnavailable("Docker 引擎未运行或当前用户无权连接")
    for image, recipe in ((COLLECTOR, "Dockerfile.collector"), (RESEARCH, "Dockerfile.research")):
        check = subprocess.run([docker, "image", "inspect", image], capture_output=True, timeout=12)
        if check.returncode:
            raise DockerUnavailable(f"缺少镜像 {image}，请执行 docker build -f {recipe} -t {image} .")


def ensure_ready():
    _docker_check(docker_cli())


def _container(job_id, image, input_dir, output_dir, network, timeout):
    docker = docker_cli()
    name = "stock-sel-" + uuid.uuid4().hex[:12]
    args = [docker, "run", "--rm", "--name", name, "--network", network,
            "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--pids-limit", "64", "--memory", "1g", "--cpus", "1", "--user", "65534:65534",
            "--tmpfs", "/tmp:rw,nosuid,noexec,size=128m",
            "--mount", f"type=bind,source={input_dir},target=/job,readonly",
            "--mount", f"type=bind,source={output_dir},target=/out", image]
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace", bufsize=1)
    lines = Queue()
    def read_output():
        for line in proc.stdout:
            lines.put(line.rstrip("\r\n"))
        lines.put(None)
    reader = threading.Thread(target=read_output, daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout
    tail = []
    results = []
    try:
        while True:
            if time.monotonic() > deadline:
                proc.kill()
                subprocess.run([docker, "kill", name], capture_output=True, timeout=10)
                raise RuntimeError(f"{image} 超过 {timeout} 秒限制")
            try:
                line = lines.get(timeout=1)
            except Empty:
                continue
            if line is None:
                break
            if line.startswith("@@LOG@@"):
                if job_id:
                    _log(job_id, line[7:])
            elif line.startswith("@@RESULT@@"):
                results.append(line[10:])
            else:
                tail.append(line)
                tail = tail[-80:]
        proc.wait(timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()
    if proc.returncode:
        raise RuntimeError("\n".join(tail)[-6000:])
    if not results:
        raise RuntimeError(f"{image} 没有返回执行结果")
    return json.loads(results[-1])


def validate_manifest(manifest):
    """Trial collect a proposed manifest and return real column/shape metadata."""
    ensure_ready()
    with tempfile.TemporaryDirectory(prefix="stock-sel-manifest-") as temp:
        base = Path(temp)
        source_dir = base / "input"
        output_dir = base / "output"
        source_dir.mkdir()
        output_dir.mkdir()
        (source_dir / "manifest.json").write_text(manifest.model_dump_json(), encoding="utf-8")
        return _container(None, COLLECTOR, source_dir, output_dir, "bridge", 180)


def create(request: ResearchRequest):
    job_id = uuid.uuid4().hex
    created = _now()
    details = {"id": job_id, "title": request.title or request.flow.title,
               "flow": request.flow.model_dump(), "manifest": request.manifest.model_dump(),
               "code": request.code, "logs": [], "artifacts": [], "snapshots": []}
    with _connect() as db:
        db.execute("INSERT INTO research_jobs VALUES (?,?,?,?,?,?)",
                   (job_id, created, created, "queued", "等待执行", json.dumps(details, ensure_ascii=False)))
    POOL.submit(_run, job_id, request)
    return get(job_id)


def _run(job_id, request):
    job_dir = BASE / job_id
    input_dir = job_dir / "input"
    collected = job_dir / "collected"
    output = job_dir / "output"
    stage = "准备"
    try:
        for directory in (input_dir, collected, output):
            directory.mkdir(parents=True, exist_ok=True)
        docker = docker_cli()
        _docker_check(docker)
        (input_dir / "manifest.json").write_text(request.manifest.model_dump_json(), encoding="utf-8")
        stage = "采集 AKShare 数据"
        _update(job_id, "running", stage)
        snapshots = _container(job_id, COLLECTOR, input_dir, collected, "bridge", 180)
        for item in snapshots:
            source = collected / item["file"]
            if hashlib.sha256(source.read_bytes()).hexdigest() != item["sha256"]:
                raise ValueError(f"数据快照校验失败：{item['id']}")
            shutil.copyfile(source, input_dir / source.name)
        (input_dir / "snapshots.json").write_text(json.dumps(snapshots, ensure_ascii=False), encoding="utf-8")
        (input_dir / "research.py").write_text(request.code, encoding="utf-8")
        stage = "执行离线 AKQuant 任务"
        _update(job_id, "running", stage, snapshots=snapshots)
        result = _container(job_id, RESEARCH, input_dir, output, "none", 300)
        for item in result["artifacts"]:
            path = output / item["file"]
            if path.is_symlink() or not path.is_file():
                raise RuntimeError(f"缺少产物文件 {item['file']}")
        report = None
        report_error = None
        if result.get("report_input") is not None:
            try:
                report = build_report(result["report_input"], title=request.title or request.flow.title,
                                      run_id=job_id, snapshots=snapshots)
            except (ValueError, KeyError, TypeError, OverflowError) as exc:
                report_error = str(exc)
        elif "run_backtest" in request.code:
            report_error = result.get("report_input_error") or "缺少结构化回测报告输入；原始产物仍可查看"
        _update(job_id, "completed", "已完成", artifacts=result["artifacts"], versions=result["versions"],
                report=report, report_error=report_error)
    except Exception as exc:
        _log(job_id, f"{type(exc).__name__}: {exc}")
        _update(job_id, "failed", "执行失败", error=f"{type(exc).__name__}: {exc}"[-2000:],
                error_stage=stage)


def get(job_id):
    with _connect() as db:
        row = db.execute("SELECT created_at,updated_at,status,stage,details FROM research_jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        return None
    return {**json.loads(row[4]), "created_at": row[0], "updated_at": row[1],
            "status": row[2], "stage": row[3]}


def recent(limit=20):
    with _connect() as db:
        rows = db.execute("SELECT id,created_at,status,stage,details FROM research_jobs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [{"id": row[0], "created_at": row[1], "status": row[2], "stage": row[3],
             "title": json.loads(row[4])["title"]} for row in rows]


def mark_interrupted():
    """A restarted API cannot resume in-process worker threads."""
    with LOCK, _connect() as db:
        rows = db.execute("SELECT id,details FROM research_jobs WHERE status IN ('queued','running')").fetchall()
        for job_id, payload in rows:
            details = json.loads(payload)
            details["error"] = "服务重启中断了任务；可以重新运行保存的代码和数据清单"
            details.setdefault("logs", []).append(details["error"])
            db.execute("UPDATE research_jobs SET updated_at=?,status='failed',stage='服务重启中断',details=? WHERE id=?",
                       (_now(), json.dumps(details, ensure_ascii=False), job_id))


def artifact_path(job_id, filename):
    job = get(job_id)
    if not job or job["status"] != "completed":
        return None
    if filename not in {item["file"] for item in job["artifacts"]}:
        return None
    path = BASE / job_id / "output" / filename
    return path if path.is_file() and not path.is_symlink() else None
