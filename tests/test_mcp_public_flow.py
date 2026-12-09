"""Public API and page contract for reopening an evidence-bound MCP run."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import mcp_jobs, mcp_plans
from app.server import app


class McpPublicFlowTests(unittest.TestCase):
    def test_reopen_completed_run_and_page_entry(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(mcp_jobs, "BASE", Path(temp)):
            job = {"id": "a" * 32, "title": "保存的回测", "created_at": "2026-12-09T00:00:00+00:00",
                   "status": "completed", "stage": "已完成", "manifest": {"schema_version": 2},
                   "snapshots": [{"sha256": "fixed"}], "report": {"observations": ["依据权益曲线"]}}
            mcp_jobs._save(job)
            with TestClient(app) as client:
                self.assertIn("官方 MCP", client.get("/").text)
                self.assertIn("研究模式", client.get("/legacy").text)
                self.assertEqual(client.get("/mcp").status_code, 200)
                self.assertIn("官方 MCP", client.get("/mcp").text)
                listed = client.get("/api/mcp/jobs").json()
                reopened = client.get("/api/mcp/jobs/" + job["id"]).json()
                self.assertEqual(listed[0]["id"], job["id"])
                self.assertEqual(reopened["snapshots"][0]["sha256"], "fixed")
                self.assertEqual(reopened["report"]["observations"], ["依据权益曲线"])

    def test_semantic_manifest_rejects_provider_selection(self):
        from app.mcp_contract import DataRequirement
        with self.assertRaises(ValidationError):
            DataRequirement.model_validate({"id": "bars", "market": "A股", "symbol": "sh600000",
                "data_type": "OHLCV", "frequency": "1d", "start": "2025-01-01", "end": "2025-06-30",
                "provider": "东方财富"})

    def test_data_error_stops_before_backtest_and_can_resume(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(mcp_jobs, "BASE", Path(temp) / "jobs"), \
                patch.object(mcp_plans, "BASE", Path(temp) / "plans"), \
                patch.object(mcp_jobs, "_image_id", return_value="sha256:test"):
            payload = {"flow": {"title": "不支持数据的任务", "summary": "验证失败终态",
                       "nodes": [{"id": "a", "label": "入场"}, {"id": "b", "label": "退出"}],
                       "edges": [{"source": "a", "target": "b"}]},
                       "manifest": {"schema_version": 2, "requirements": [{"id": "bars", "market": "美股",
                           "symbol": "AAPL", "data_type": "OHLCV", "frequency": "1d",
                           "start": "2025-01-01", "end": "2025-02-01"}]},
                       "code": "from akquant import Strategy\nclass S(Strategy):\n def on_bar(self, bar): pass\n"}
            with TestClient(app) as client:
                draft = client.post("/api/mcp/plans", json={"flow": payload["flow"], "manifest": payload["manifest"]})
                self.assertEqual(draft.status_code, 201)
                payload["plan_id"] = draft.json()["id"]
                self.assertEqual(client.post("/api/mcp/jobs", json=payload).status_code, 409)
                self.assertEqual(client.post("/api/mcp/code", json={"plan_id": payload["plan_id"],
                    "flow": payload["flow"], "manifest": payload["manifest"]}).status_code, 409)
                self.assertEqual(client.post("/api/mcp/plans/" + payload["plan_id"] + "/confirm").status_code, 200)
                created = client.post("/api/mcp/jobs", json=payload)
                self.assertEqual(created.status_code, 202)
                job_id = created.json()["id"]
                for _ in range(30):
                    job = client.get("/api/mcp/jobs/" + job_id).json()
                    if job["status"] == "failed":
                        break
                    time.sleep(.05)
                self.assertEqual(job["status"], "failed")
                self.assertEqual(job["error_stage"], "采集数据")
                self.assertNotIn("backtest", job)
                resumed = client.post("/api/mcp/jobs/" + job_id + "/resume")
                self.assertEqual(resumed.status_code, 202)
                for _ in range(30):
                    if client.get("/api/mcp/jobs/" + job_id).json()["status"] == "failed":
                        break
                    time.sleep(.05)


if __name__ == "__main__":
    unittest.main()
