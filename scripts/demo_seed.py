"""Seed a throwaway DB with realistic sessions for looking at the dashboard.

    AGENT_TOWER_HOME=/tmp/tower-demo uv run python scripts/demo_seed.py
    AGENT_TOWER_HOME=/tmp/tower-demo uv run agent-tower
"""
import os
import time

from agent_tower import db, store
from agent_tower.config import load_config
from agent_tower.hook import claude_pid

cfg = load_config()
c = db.connect(cfg.db)
t = time.time()
mypid = claude_pid() or os.getppid()


def h(ev, sid, ts, cwd, **kw):
    store.ingest_hook(c, {"hook_event_name": ev, "session_id": sid, "cwd": cwd, **kw},
                      {"pid": kw.pop("_pid", mypid), "tmux_pane": "%3", "git_branch": "main"}, ts=t - ts)


R = "/home/dev/ml-lab"
h("SessionStart", "a1b2c3", 3600, R, source="startup", session_title="ranker cold-start eval")
h("UserPromptSubmit", "a1b2c3", 3500, R, prompt="evaluate ranker on cold users")
store.register(c, "a1b2c3", "Evaluate ranker on cold-start users vs baseline", "eval table in PR, CI green", ts=t - 3490)
store.status_update(c, "a1b2c3", status="working", current_task="running eval on val split",
                    next_action="compare NDCG@10 vs baseline", ts=t - 300)
h("SubagentStart", "a1b2c3", 280, R, agent_id="ag1", agent_type="Explore")
store.register(c, "a1b2c3/ag1", "Find where cold users are filtered in the split", parent_key="a1b2c3", ts=t - 279)
h("PreToolUse", "a1b2c3", 30, R, agent_id="ag1", agent_type="Explore", tool_name="Grep",
  tool_input={"pattern": "cold_user"}, tool_use_id="g1")
h("SubagentStart", "a1b2c3", 200, R, agent_id="ag2", agent_type="general-purpose")
h("SubagentStop", "a1b2c3", 60, R, agent_id="ag2", agent_type="general-purpose", last_assistant_message="done")
store.task_complete(c, "a1b2c3", "built val split", "412k rows", ts=t - 1200)
h("PreToolUse", "a1b2c3", 5, R, tool_name="Bash", tool_input={"command": "uv run ml eval --split val"}, tool_use_id="b1")

S = "/home/dev/web-app"
h("SessionStart", "d4e5f6", 7200, S, source="startup", session_title="web-app staging deploy")
store.register(c, "d4e5f6", "Deploy web-app to staging with new ranker", ts=t - 7100)
h("PreToolUse", "d4e5f6", 400, S, tool_name="Bash", tool_input={"command": "bash infra/deploy.sh staging"}, tool_use_id="x")
h("Notification", "d4e5f6", 390, S, notification_type="permission_prompt",
  message="Claude needs your permission to use Bash")
store.status_update(c, "d4e5f6", current_task="deploying to staging", next_action="smoke test /health", ts=t - 395)

RS = "/home/dev/analytics"
h("SessionStart", "778899", 5400, RS, source="startup", session_title="churn-analysis rerun")
store.register(c, "778899", "Rerun churn analysis on Nov data", ts=t - 5300)
h("PostToolUseFailure", "778899", 1300, RS, tool_name="Bash", tool_input={"command": "make data"},
  tool_use_id="f", error="AccessDenied: s3://analytics-data/...")
store.add_blocker(c, "778899", "no read access to s3://analytics-data/nov — need IAM change", ts=t - 1250)
store.status_update(c, "778899", current_task="pull Nov interactions", next_action="rerun notebook", ts=t - 1250)

h("SessionStart", "aabbcc", 2400, R, source="startup", session_title="sync speedup #3")
store.register(c, "aabbcc", "Cut nightly sync wall time below 20 min", ts=t - 2390)
h("PreToolUse", "aabbcc", 1500, R, tool_name="Bash", tool_input={"command": "pytest tests/sync -x"}, tool_use_id="p")
store.status_update(c, "aabbcc", status="working", current_task="benchmarking batched upserts", ts=t - 1490)

h("SessionStart", "ddeeff", 900, "/home/dev", source="startup")
h("UserPromptSubmit", "ddeeff", 880, "/home/dev", prompt="what's running in AWS right now?")
h("Stop", "ddeeff", 820, "/home/dev", last_assistant_message="2 training jobs, dev box")

h("SessionStart", "112233", 9000, R, source="startup", session_title="feature proposal #171")
store.register(c, "112233", "Write proposal for a new ranking feature", ts=t - 8900)
store.task_complete(c, "112233", "proposal posted as #171", ts=t - 4000)
h("SessionEnd", "112233", 3900, R, reason="prompt_input_exit")
from agent_tower import runs  # noqa: E402

# a watcher subagent reporting a SageMaker run for the ranker session
h("SubagentStart", "a1b2c3", 3000, R, agent_id="w1", agent_type="general-purpose")
import math  # noqa: E402
for e in range(1, 9):
    runs.report(c, "M12-ranker-cold", reporter="a1b2c3/w1", name="M12 ranker cold-start", epoch=e, total_epochs=20,
                metrics={"val_ndcg10": 0.18 + 0.035 * math.log(e + 1) + (0.004 if e == 6 else 0), "loss": 2.4 / math.sqrt(e)},
                primary_metric="val_ndcg10", target=0.2405, link="https://console.aws.amazon.com/sagemaker/jobs/m12",
                ts=t - 2900 + e * 330)
# a stalled run under the sync-speedup session
for e in range(1, 4):
    runs.report(c, "E70-ranker-multi", reporter="aabbcc", epoch=e, total_epochs=12,
                metrics={"val_ndcg10": 0.21 + e * 0.004, "val_loss": 1.9 - e * 0.05}, ts=t - 4000 + e * 400)
# finished run
for e in range(1, 6):
    runs.report(c, "E68-baseline", reporter="112233", epoch=e, total_epochs=5,
                metrics={"val_ndcg10": 0.20 + e * 0.006}, target=0.22, ts=t - 8000 + e * 300)
runs.report(c, "E68-baseline", status="finished", ts=t - 6400)
print("seeded", cfg.db)
