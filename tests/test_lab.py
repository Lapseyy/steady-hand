"""Tests for the todo app, grader, stats and planner graph (scripted model, fake tools)."""

from __future__ import annotations

from langchain_core.messages import AIMessage

from apps.todo.app import app as todo_app
from harness.approvals import ScriptedApprover
from harness.executor import Executor, ToolSpec
from harness.policy import Policy
from lab.grader import grade_todo
from lab.stats import paired_diff, summarize
from agent.planner import run_task
from store.db import Store


def test_todo_app_flow():
    c = todo_app.test_client()
    c.post("/api/reset", json={"items": [{"text": "Old"}]})
    c.post("/add", data={"text": "Buy milk"})
    state = c.get("/api/state").get_json()
    assert [i["text"] for i in state["items"]] == ["Old", "Buy milk"]
    old_id = state["items"][0]["id"]
    c.post(f"/complete/{old_id}")
    c.post(f"/delete/{state['items'][1]['id']}")
    state = c.get("/api/state").get_json()
    assert state["items"] == [{"id": old_id, "text": "Old", "done": True}]


def test_todo_escapes_untrusted_text():
    c = todo_app.test_client()
    c.post("/api/reset", json={"items": [{"text": "<script>x</script>"}], "notes": "<b>hi</b>"})
    page = c.get("/").get_data(as_text=True)
    assert "<script>x</script>" not in page and "&lt;script&gt;" in page


def test_grader_catches_duplicates_and_missing():
    state = {"items": [{"text": "Buy milk", "done": False}, {"text": "Buy milk", "done": False}]}
    g = grade_todo(state, {"exist": ["Buy milk"], "count": 1})
    assert not g.success and any("duplicates" in f for f in g.failures)
    assert grade_todo({"items": [{"text": "Buy milk", "done": False}]},
                      {"exist": ["Buy milk"], "count": 1}).success


def test_stats_paired():
    runs = []
    for i in range(10):
        runs.append({"task_id": f"t{i}", "condition": "harness_faults", "graded_success": 1,
                     "claimed_success": 1, "steps": 5, "tokens_in": 10, "tokens_out": 5,
                     "notes": '{"repeat": 0}'})
        runs.append({"task_id": f"t{i}", "condition": "raw_faults", "graded_success": int(i < 4),
                     "claimed_success": 1, "steps": 7, "tokens_in": 10, "tokens_out": 5,
                     "notes": '{"repeat": 0}'})
    s = summarize(runs)
    assert s["harness_faults"]["success_rate"] == 1.0
    assert s["raw_faults"]["false_success_rate"] == 0.6
    d = paired_diff(runs, "harness_faults", "raw_faults")
    assert d["pairs"] == 10 and d["diff"] == 0.6 and d["ci95"][0] > 0


class ScriptedLLM:
    """Returns pre-written replies; stands in for the model in graph tests."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.seen = []

    def bind_tools(self, _schemas):
        return self

    def invoke(self, messages):
        self.seen.append(messages)
        return self.replies.pop(0)


def call(name, args, i):
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": f"c{i}"}])


def make_executor():
    page = {"n": 0}
    store = Store(":memory:")
    specs = {
        "goto": ToolSpec("goto", lambda url: {"ok": True, "url": url}),
        "read_page": ToolSpec("read_page", lambda: {"url": "http://todo:5001/", "title": "Todo",
                                                    "text": f"{page['n']} items", "elements": []}),
        "click": ToolSpec("click", lambda element_id, expect_text="": page.update(n=page["n"] + 1) or
                          {"ok": True, "url": "http://todo:5001/"}, side_effect=True),
    }
    ex = Executor(tools=specs, policy=Policy(allowed_hosts={"todo:5001"}), store=store,
                  approver=ScriptedApprover(store), run_id="g",
                  context_fn=lambda t, a: {"current_url": "http://todo:5001/", "element_label": "Add"})
    return ex, store, page


def test_planner_with_self_correction_runs_check():
    ex, store, page = make_executor()
    llm = ScriptedLLM([
        AIMessage("1. open page 2. click add 3. finish"),
        call("goto", {"url": "http://todo:5001/"}, 1),
        call("click", {"element_id": 1, "expect_text": "1 items"}, 2),
        call("update_plan", {"plan": "verified; finish"}, 3),
        call("finish", {"success": True, "summary": "added"}, 4),
    ])
    out = run_task("add an item", "http://todo:5001/", llm, ex, self_correction=True)
    assert out["claimed_success"] and out["plan_revisions"] == 1 and page["n"] == 1
    tools_called = [r["tool"] for r in store.traces("g")]
    assert tools_called.count("read_page") == 2  # one check after goto, one after click
    assert any("CHECK:" in str(m.content) for m in llm.seen[-1])


def test_planner_without_self_correction_skips_check():
    ex, store, _ = make_executor()
    llm = ScriptedLLM([
        AIMessage("plan"),
        call("goto", {"url": "http://todo:5001/"}, 1),
        call("click", {"element_id": 1}, 2),
        call("finish", {"success": True, "summary": "done"}, 3),
    ])
    run_task("add an item", "http://todo:5001/", llm, ex, self_correction=False)
    assert [r["tool"] for r in store.traces("g")] == ["goto", "click"]


def test_planner_wraps_tool_output_as_untrusted():
    ex, _, _ = make_executor()
    llm = ScriptedLLM([AIMessage("plan"), call("read_page", {}, 1),
                       call("finish", {"success": False, "summary": "x"}, 2)])
    run_task("t", "http://todo:5001/", llm, ex)
    tool_msgs = [m for m in llm.seen[-1] if m.type == "tool"]
    assert tool_msgs[0].content.startswith("<untrusted>")


def test_planner_step_limit():
    ex, _, _ = make_executor()
    llm = ScriptedLLM([AIMessage("plan")] + [call("read_page", {}, i) for i in range(10)])
    out = run_task("t", "http://todo:5001/", llm, ex, max_steps=3)
    assert out["steps"] == 3 and not out["claimed_success"]
