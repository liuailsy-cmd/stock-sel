"""Versioned confirmation gate for semantic MCP plans."""

import json
import threading
import uuid
from datetime import datetime, timezone

from app.engine import ROOT
from app.flow import Flow
from app.mcp_contract import SemanticManifest

BASE = ROOT / "data" / "mcp-plans"
LOCK = threading.RLock()


def _now():
    return datetime.now(timezone.utc).isoformat()


def get(plan_id):
    if len(plan_id) != 32 or any(c not in "0123456789abcdef" for c in plan_id):
        return None
    path = BASE / (plan_id + ".json")
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _save(plan):
    BASE.mkdir(parents=True, exist_ok=True)
    path = BASE / (plan["id"] + ".json")
    temporary = BASE / (plan["id"] + ".tmp")
    temporary.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def create(flow: Flow, manifest: SemanticManifest, assumptions=None, steps=None):
    plan = {"id": uuid.uuid4().hex, "status": "draft", "created_at": _now(),
            "flow": flow.model_dump(mode="json"), "manifest": manifest.model_dump(mode="json"),
            "assumptions": assumptions or [], "steps": steps or []}
    with LOCK:
        _save(plan)
    return plan


def confirm(plan_id):
    with LOCK:
        plan = get(plan_id)
        if plan is None:
            return None
        if plan["status"] == "draft":
            plan.update(status="confirmed", confirmed_at=_now())
            _save(plan)
        return plan


def require_confirmed(plan_id, flow: Flow, manifest: SemanticManifest):
    plan = get(plan_id)
    if not plan or plan["status"] != "confirmed":
        raise ValueError("必须先确认规则和语义数据清单")
    if plan["flow"] != flow.model_dump(mode="json") or plan["manifest"] != manifest.model_dump(mode="json"):
        raise ValueError("规则或数据需求已修改；请重新确认")
    return plan
