"""Run editable strategy code only inside a restricted Docker container."""

import json
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

from app.engine import DATA_FILE, ROOT
from app.flow import Flow

IMAGE = "stock-sel-runner:0.1"


class DockerUnavailable(RuntimeError):
    """The container runtime or runner image is unavailable."""


def docker_cli() -> str:
    docker = shutil.which("docker")
    if not docker:
        candidate = Path.home() / "AppData/Local/Programs/DockerDesktop/resources/bin/docker.exe"
        docker = str(candidate) if candidate.exists() else None
    if not docker:
        raise DockerUnavailable("Docker CLI 尚未就绪")
    return docker


def ensure_runner_ready() -> None:
    docker = docker_cli()
    try:
        status = subprocess.run([docker, "info", "--format", "{{.ServerVersion}}"],
                                capture_output=True, text=True, timeout=12)
    except subprocess.TimeoutExpired as exc:
        raise DockerUnavailable("Docker Desktop 正在启动或未响应，请稍后重试") from exc
    if status.returncode:
        raise DockerUnavailable("Docker 引擎未运行。请启动 Docker Desktop，等待状态显示运行中后重试")
    image = subprocess.run([docker, "image", "inspect", IMAGE],
                           capture_output=True, text=True, timeout=12)
    if image.returncode:
        raise DockerUnavailable(f"回测镜像 {IMAGE} 不存在，请在项目目录执行 docker build -f Dockerfile.runner -t {IMAGE} .")


def run_isolated(code: str, flow: Flow, start: str, end: str) -> dict:
    docker = docker_cli()
    if not DATA_FILE.exists():
        raise RuntimeError("回测行情文件不存在")

    with tempfile.TemporaryDirectory(prefix="stock-sel-job-", dir=ROOT / "data") as temp:
        work = Path(temp)
        (work / "strategy.py").write_text(code, encoding="utf-8")
        (work / "config.json").write_text(json.dumps({"start": start, "end": end, "flow": flow.model_dump()}, ensure_ascii=False), encoding="utf-8")
        shutil.copyfile(DATA_FILE, work / "quotes.csv")
        name = "stock-sel-" + uuid.uuid4().hex[:12]
        args = [docker, "run", "--rm", "--name", name, "--network", "none", "--read-only",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "64",
                "--memory", "768m", "--cpus", "1", "--user", "65534:65534",
                "--tmpfs", "/tmp:rw,nosuid,noexec,size=64m",
                "--mount", f"type=bind,source={work},target=/job,readonly", IMAGE]
        try:
            process = subprocess.run(args, capture_output=True, text=True, timeout=90)
        except subprocess.TimeoutExpired as exc:
            subprocess.run([docker, "kill", name], capture_output=True, timeout=10)
            raise RuntimeError("回测超过 90 秒，已终止") from exc
        logs = [line[len("@@LOG@@"):] for line in process.stdout.splitlines() if line.startswith("@@LOG@@")]
        if process.returncode:
            details = (process.stderr or process.stdout)[-4000:]
            if "failed to connect to the docker API" in details or "Cannot connect to the Docker daemon" in details:
                raise DockerUnavailable("Docker 引擎连接中断。请确认 Docker Desktop 正在运行后重试")
            raise RuntimeError("隔离回测失败：\n" + "\n".join(logs) + "\n" + details)
        marker = "@@RESULT@@"
        lines = [line for line in process.stdout.splitlines() if line.startswith(marker)]
        if not lines:
            raise RuntimeError("隔离回测未返回结果")
        result = json.loads(lines[-1][len(marker):])
        result["logs"] = logs
        return result
