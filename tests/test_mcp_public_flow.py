"""Public API and page contract for reopening an evidence-bound MCP run."""

import csv
import hashlib
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import mcp_agents, mcp_jobs, mcp_plans
from app.server import app


class McpPublicFlowTests(unittest.TestCase):
    def test_execution_method_routes_advanced_code(self):
        from app.mcp_contract import execution_method
        self.assertEqual(execution_method("def run(datasets): return {}"), "隔离 Python API")
        self.assertEqual(execution_method("from akquant import Strategy\nclass S(Strategy): pass"), "AKQuant MCP")
        self.assertEqual(execution_method("from akquant import Strategy\nclass S(Strategy): pass\ndef run(): pass"), "AKQuant MCP")

    def test_python_report_rejects_cash_mismatch(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            (work / "artifact_0.csv").write_text("timestamp,equity\n2025-01-02,200000\n2025-01-03,201000\n", encoding="utf-8")
            report_input = {"execution": {"initial_cash": 100000}, "equity": [
                {"date": "2025-01-02", "value": 200000}, {"date": "2025-01-03", "value": 201000}]}
            with self.assertRaisesRegex(ValueError, "初始资金"):
                mcp_jobs._verify_python_report(report_input, [{"name": "equity", "file": "artifact_0.csv"}], work, 200000)

    def test_failed_strategy_check_returns_diagnostics_and_editable_code(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(mcp_plans, "BASE", Path(temp)):
            flow = {"title": "检查失败", "summary": "保留代码", "nodes": [
                {"id": "a", "label": "入场"}, {"id": "b", "label": "退出"}],
                "edges": [{"source": "a", "target": "b"}]}
            manifest = {"schema_version": 2, "requirements": [{"id": "bars", "market": "A股",
                "symbol": "sh600000", "data_type": "OHLCV", "frequency": "1d",
                "start": "2025-01-01", "end": "2025-02-01"}]}
            with TestClient(app) as client:
                draft = client.post("/api/mcp/plans", json={"flow": flow, "manifest": manifest}).json()
                client.post("/api/mcp/plans/" + draft["id"] + "/confirm")
                failure = {"status": "failed", "code": "class S(:", "check": {"ok": False,
                    "diagnostics": [{"message": "语法错误"}]}, "error": "连续 3 次检查失败"}
                with patch.object(mcp_agents, "write_code", return_value=failure):
                    response = client.post("/api/mcp/code", json={"plan_id": draft["id"],
                        "flow": flow, "manifest": manifest})
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()["code"], "class S(:")
                self.assertEqual(response.json()["check"]["diagnostics"][0]["message"], "语法错误")

    def test_combined_dataset_uses_requirement_ids_after_reordered_resume(self):
        from app.mcp_contract import DataRequirement
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            requirements = []
            snapshots = []
            for item_id, symbol, price in (("first", "sh600000", "10"), ("second", "sz000001", "20")):
                requirement = DataRequirement.model_validate({"id": item_id, "market": "A股", "symbol": symbol,
                    "data_type": "OHLCV", "frequency": "1d", "start": "2025-01-01", "end": "2025-01-03"})
                requirements.append(requirement)
                source = work / (item_id + ".csv")
                source.write_text("date,open,high,low,close,volume\n2025-01-02," +
                                  ",".join([price] * 4) + ",100\n", encoding="utf-8")
                snapshots.append({"requirement_id": item_id, "file": source.name,
                                  "sha256": hashlib.sha256(source.read_bytes()).hexdigest()})
            mcp_jobs._combined_dataset(work, requirements, list(reversed(snapshots)))
            with (work / "combined.csv").open(newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual({row["symbol"]: row["close"] for row in rows},
                             {"sh600000": "10", "sz000001": "20"})

    def test_reopen_completed_run_and_page_entry(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(mcp_jobs, "BASE", Path(temp)):
            output = Path(temp) / ("a" * 32) / "output"
            output.mkdir(parents=True)
            artifact = output / "artifact_0.json"
            artifact.write_text('{"rows":117}', encoding="utf-8")
            job = {"id": "a" * 32, "title": "保存的回测", "created_at": "2026-12-09T00:00:00+00:00",
                   "status": "completed", "stage": "已完成", "manifest": {"schema_version": 2},
                   "snapshots": [{"sha256": "fixed"}], "report": {"observations": ["依据权益曲线"]},
                   "artifacts": [{"file": artifact.name, "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest()}]}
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
                self.assertEqual(client.get("/api/mcp/jobs/" + job["id"] + "/artifacts/artifact_0.json").json(), {"rows": 117})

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
                self.assertEqual(job["failed_requirement_id"], "bars")
                self.assertEqual(job["attempts"][0]["requirement_id"], "bars")
                self.assertNotIn("backtest", job)
                resumed = client.post("/api/mcp/jobs/" + job_id + "/resume")
                self.assertEqual(resumed.status_code, 202)
                for _ in range(30):
                    if client.get("/api/mcp/jobs/" + job_id).json()["status"] == "failed":
                        break
                    time.sleep(.05)


if __name__ == "__main__":
    unittest.main()
