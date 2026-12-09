"""Re-run a saved research task with a fresh AKShare snapshot."""

import sys
import time

from app import research_jobs
from app.research_contract import ResearchRequest

if len(sys.argv) != 2:
    raise SystemExit("usage: python -m scripts.replay_research <job-id>")
source = research_jobs.get(sys.argv[1])
if source is None:
    raise SystemExit("job not found")
job = research_jobs.create(ResearchRequest.model_validate({
    "title": source["title"] + " · 再运行", "flow": source["flow"],
    "manifest": source["manifest"], "code": source["code"],
}))
print("job", job["id"], flush=True)
for _ in range(360):
    job = research_jobs.get(job["id"])
    if job["status"] in ("completed", "failed"):
        print(job["status"], job["stage"], flush=True)
        print("\n".join(job["logs"][-12:]), flush=True)
        print([(item["name"], item["kind"], len(item["preview"].get("data", []))
                if isinstance(item["preview"], dict) else 0) for item in job["artifacts"]], flush=True)
        raise SystemExit(0 if job["status"] == "completed" else 1)
    time.sleep(1)
raise SystemExit("job timeout")
