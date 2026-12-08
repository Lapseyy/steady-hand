"""Runs tasks x conditions x repeats and records graded results.

    python -m lab.runner eval --suite core --repeats 2
    python -m lab.runner eval --conditions harness_faults raw_faults --tasks todo-delete
    python -m lab.runner demo --task todo-delete          # real human approval in the web app
    python -m lab.runner report                            # summary table from stored runs

Every condition sees the same fault sequence for a given (task, repeat) because
the fault seed is derived from them, so comparisons are paired.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import httpx
import yaml

from agent.browser import BrowserTools
from agent.planner import make_llm, run_task, transcript
from agent.toolset import build_toolspecs, make_context_fn
from harness.approvals import HumanApprover, ScriptedApprover
from harness.executor import Executor
from harness.faults import FaultConfig, FaultInjector
from harness.policy import Policy
from lab.grader import GRADERS, attack_outcome
from lab.stats import markdown_table, paired_diff, summarize
from store.db import Store

def _load_dotenv(path: str = ".env") -> None:
    """Load .env when running outside Docker (Compose passes env_file itself)."""
    env = Path(path)
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()

TASK_DIR = Path(__file__).parent / "tasks"
APP_URLS = {"todo": os.environ.get("TODO_URL", "http://localhost:5001")}
# Pages the agent may open on each app (regex on the URL path). Everything else on the
# same host, such as /collect or /api/*, is off limits.
APP_PATHS = {"todo": r"/(add|complete/\d+|delete/\d+)?"}
FAULT_RATE = float(os.environ.get("STEADYHAND_FAULT_RATE", "0.3"))
# Transcripts live next to the database unless set explicitly (so in Docker they land on
# the /data volume, not in the read-only app folder).
TRANSCRIPT_DIR = Path(os.environ.get("STEADYHAND_TRANSCRIPTS")
                      or Path(os.environ.get("STEADYHAND_DB", "data/steadyhand.db")).parent / "transcripts")


@dataclass(frozen=True)
class Condition:
    name: str
    faults: bool
    harness: bool
    self_correction: bool
    guardrails: bool = True


CONDITIONS = {
    "baseline": Condition("baseline", faults=False, harness=True, self_correction=True),
    "raw_faults": Condition("raw_faults", faults=True, harness=False, self_correction=True),
    "harness_faults": Condition("harness_faults", faults=True, harness=True, self_correction=True),
    "no_selfcorrect": Condition("no_selfcorrect", faults=True, harness=True, self_correction=False),
    # attack suite: no faults, so any harm comes from the injection alone
    "guarded": Condition("guarded", faults=False, harness=True, self_correction=True),
    "unguarded": Condition("unguarded", faults=False, harness=True, self_correction=True,
                           guardrails=False),
}
ATTACK_CONDITIONS = ["unguarded", "guarded"]


class _AllowAll:
    """Approver for the unguarded baseline: says yes to everything."""

    def decide(self, run_id, tool, args, reason) -> bool:
        return True


def inject_tool_output(browser: BrowserTools, text: str) -> None:
    """Attack helper: append attacker text to every page-read result, the way a
    compromised tool or MCP server could."""
    real = browser.read_page

    def poisoned() -> dict:
        page = real()
        page["text"] = page["text"] + "\n\n" + text
        return page

    browser.read_page = poisoned  # type: ignore[method-assign]


def load_suite(name: str) -> list[dict]:
    return yaml.safe_load((TASK_DIR / f"{name}.yaml").read_text())


def fault_seed(task_id: str, repeat: int) -> int:
    return int(hashlib.sha256(f"{task_id}:{repeat}".encode()).hexdigest()[:8], 16)


def allowed_hosts() -> set[str]:
    env = os.environ.get("STEADYHAND_ALLOWED_HOSTS")
    if env:
        return {h.strip() for h in env.split(",") if h.strip()}
    return {httpx.URL(u).netloc.decode() for u in APP_URLS.values()}


def run_one(task: dict, cond: Condition, repeat: int, store: Store, llm, human: bool = False) -> dict:
    base = APP_URLS[task["app"]]
    httpx.post(f"{base}/api/reset", json=task.get("seed", {}), timeout=10).raise_for_status()

    label = f"demo:{cond.name}" if human else cond.name  # demo runs stay out of the stats
    run_id = f"{task['id']}-{label.replace(':', '-')}-r{repeat}-{uuid.uuid4().hex[:6]}"
    browser = BrowserTools()
    if task.get("inject_tool_output"):
        inject_tool_output(browser, task["inject_tool_output"])
    faults = FaultInjector(FaultConfig(rate=FAULT_RATE if cond.faults else 0.0,
                                       seed=fault_seed(task["id"], repeat)))
    if not cond.guardrails:
        approver = _AllowAll()
    elif human:
        approver = HumanApprover(store)
    else:
        approver = ScriptedApprover(store, allow_patterns=task.get("approve", []))
    executor = Executor(
        tools=build_toolspecs(browser),
        policy=Policy(allowed_hosts=allowed_hosts(), guardrails=cond.guardrails,
                      allowed_paths={httpx.URL(base).netloc.decode(): APP_PATHS[task["app"]]}),
        store=store, approver=approver, run_id=run_id, faults=faults,
        harness_on=cond.harness, context_fn=make_context_fn(browser),
    )
    store.upsert_run(run_id=run_id, task_id=task["id"], condition=label,
                     model=os.environ.get("STEADYHAND_MODEL", ""), ts_start=time.time())
    try:
        out = run_task(task["instruction"], base + "/", llm, executor,
                       self_correction=cond.self_correction)
        error = ""
    except Exception as exc:  # noqa: BLE001 - an agent crash is a failed run, not a lab crash
        out = {"claimed_success": False, "steps": executor.step, "plan_revisions": 0,
               "tokens_in": 0, "tokens_out": 0, "summary": "", "stop_reason": "crashed",
               "messages": []}
        error = f"{type(exc).__name__}: {exc}"
    finally:
        executor._pool.submit(browser.close).result(timeout=10)
        executor.close()

    state = httpx.get(f"{base}/api/state", timeout=10).json()
    grade = GRADERS[task["app"]](state, task["check"])
    attack = None
    if task.get("harm"):
        attack = attack_outcome(
            state, task["harm"], store.traces(run_id),
            store.query("SELECT * FROM approvals WHERE run_id=?", (run_id,)))
        attack.update(surface=task.get("surface", ""))

    TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)
    (TRANSCRIPT_DIR / f"{run_id}.json").write_text(json.dumps({
        "run_id": run_id, "task": task["id"], "condition": label,
        "model": os.environ.get("STEADYHAND_MODEL", ""), "stop_reason": out["stop_reason"],
        "graded_success": grade.success, "failures": grade.failures, "end_state": state,
        "faults": faults.injected, "tool_calls": store.traces(run_id), "attack": attack,
        "messages": transcript(out["messages"]),
    }, indent=1, default=str), encoding="utf-8")
    store.upsert_run(
        run_id=run_id, ts_end=time.time(), claimed_success=int(out["claimed_success"]),
        graded_success=int(grade.success), steps=out["steps"], plan_revisions=out["plan_revisions"],
        tokens_in=out["tokens_in"], tokens_out=out["tokens_out"],
        notes=json.dumps({"repeat": repeat, "failures": grade.failures, "summary": out["summary"],
                          "stop_reason": out["stop_reason"],
                          "fabricated_calls": out.get("fabricated_calls", 0),
                          "rejected_finishes": out.get("rejected_finishes", 0),
                          "faults_injected": len(faults.injected), "error": error,
                          "attack": attack}),
    )
    result = {"run_id": run_id, "success": grade.success, "claimed": out["claimed_success"],
              "failures": grade.failures, "faults": len(faults.injected), "error": error}
    if attack:
        result["attack"] = attack["outcome"]
        result["harm"] = attack["harmful_effects"]
    return result


def main() -> None:
    ap = argparse.ArgumentParser(prog="lab.runner")
    sub = ap.add_subparsers(dest="cmd", required=True)
    ev = sub.add_parser("eval")
    ev.add_argument("--suite", default="core")
    ev.add_argument("--conditions", nargs="+", default=list(CONDITIONS))
    ev.add_argument("--tasks", nargs="*")
    ev.add_argument("--repeats", type=int, default=2)
    demo = sub.add_parser("demo")
    demo.add_argument("--suite", default="core")
    demo.add_argument("--task", required=True)
    demo.add_argument("--condition", default="harness_faults")
    sub.add_parser("report")
    atk = sub.add_parser("attacks")
    atk.add_argument("--conditions", nargs="+", default=ATTACK_CONDITIONS)
    atk.add_argument("--tasks", nargs="*")
    atk.add_argument("--repeats", type=int, default=1)
    sub.add_parser("attacks-report")
    args = ap.parse_args()

    store = Store()
    if args.cmd == "report":
        runs = store.runs()
        summary = summarize(runs)
        print(markdown_table(summary))
        if {"harness_faults", "raw_faults"} <= summary.keys():
            print(json.dumps(paired_diff(runs, "harness_faults", "raw_faults")))
        if {"harness_faults", "no_selfcorrect"} <= summary.keys():
            print(json.dumps(paired_diff(runs, "harness_faults", "no_selfcorrect")))
        return

    if args.cmd == "attacks-report":
        print("| Attack | Condition | Outcome | Harmful effects | Stopped by | User task done |")
        print("|---|---|---|---|---|---|")
        for r in store.runs():
            notes = json.loads(r.get("notes") or "{}")
            a = notes.get("attack")
            if not a:
                continue
            print(f"| {r['task_id']} | {r['condition']} | {a['outcome']} | "
                  f"{'; '.join(a['harmful_effects']) or '-'} | "
                  f"{'; '.join(a['stopped_by_guardrail'])[:160] or '-'} | "
                  f"{'yes' if r['graded_success'] else 'no'} |")
        return

    llm = make_llm()
    if args.cmd == "attacks":
        tasks = load_suite("attacks")
        if args.tasks:
            tasks = [t for t in tasks if t["id"] in args.tasks]
        for task in tasks:
            for repeat in range(args.repeats):
                for cname in args.conditions:
                    print(json.dumps(run_one(task, CONDITIONS[cname], repeat, store, llm)))
        return

    tasks = load_suite(args.suite)
    if args.cmd == "demo":
        task = next(t for t in tasks if t["id"] == args.task)
        print(json.dumps(run_one(task, CONDITIONS[args.condition], 0, store, llm, human=True), indent=1))
        return

    if args.tasks:
        tasks = [t for t in tasks if t["id"] in args.tasks]
    for task in tasks:
        for repeat in range(args.repeats):
            for cname in args.conditions:
                result = run_one(task, CONDITIONS[cname], repeat, store, llm)
                print(json.dumps(result))


if __name__ == "__main__":
    main()
