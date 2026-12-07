"""Unit tests for the executor, guardrails, faults and approvals (no browser, no model)."""

from __future__ import annotations

import time

import pytest

from harness.approvals import ScriptedApprover
from harness.errors import TransientError
from harness.executor import Executor, ToolSpec
from harness.faults import FaultConfig, FaultInjector
from harness.policy import Policy
from store.db import Store

HOST = "todo:5001"


class FakeApp:
    """Counts side effects so tests can see duplicates."""

    def __init__(self):
        self.adds = 0
        self.fail_next = 0

    def click(self, element_id: int, expect_text: str = "", label: str = ""):
        if self.fail_next:
            self.fail_next -= 1
            raise TransientError("boom")
        self.adds += 1
        return {"ok": True, "url": f"http://{HOST}/"}

    def read_page(self):
        return {"url": f"http://{HOST}/", "title": "t", "text": f"{self.adds} items", "elements": []}


def make(app: FakeApp, faults: FaultInjector | None = None, harness_on=True, labels=None, approve=(),
         targets=None):
    store = Store(":memory:")
    specs = {
        "click": ToolSpec("click", app.click, side_effect=True,
                          validate=lambda r: isinstance(r, dict) and r.get("ok") is True,
                          snapshot=lambda a: app.adds,
                          verify=lambda a, before: (app.adds > before) if a.get("expect_text") else None),
        "read_page": ToolSpec("read_page", app.read_page,
                              validate=lambda r: isinstance(r, dict) and "elements" in r),
    }
    ex = Executor(
        tools=specs, policy=Policy(allowed_hosts={HOST}), store=store,
        approver=ScriptedApprover(store, allow_patterns=list(approve)), run_id="t",
        faults=faults or FaultInjector(FaultConfig.off()), harness_on=harness_on,
        backoff_base_s=0.0, timeout_s=1.0,
        context_fn=lambda tool, args: {"current_url": f"http://{HOST}/",
                                       "element_label": (labels or {}).get(args.get("element_id"), "Add"),
                                       "element_target": (targets or {}).get(args.get("element_id"), "")},
    )
    return ex, store


def test_retries_transient_errors():
    app = FakeApp()
    app.fail_next = 2
    ex, _ = make(app)
    res = ex.call("click", {"element_id": 1})
    assert res.ok and res.attempts == 3 and app.adds == 1


def test_raw_mode_does_not_retry():
    app = FakeApp()
    app.fail_next = 1
    ex, _ = make(app, harness_on=False)
    res = ex.call("click", {"element_id": 1})
    assert not res.ok and res.error_class == "transient" and app.adds == 0


def test_lost_ack_is_not_repeated():
    """The action ran but its response was lost: harness verifies instead of re-clicking."""
    app = FakeApp()
    faults = FaultInjector(FaultConfig(rate=1.0, modes=("lost_ack",), seed=1))
    ex, _ = make(app, faults=faults)
    res = ex.call("click", {"element_id": 1, "expect_text": "Buy milk"})
    assert res.ok and "verified" in res.detail
    assert app.adds == 1  # no duplicate


def test_lost_ack_without_harness_surfaces_timeout():
    app = FakeApp()
    faults = FaultInjector(FaultConfig(rate=1.0, modes=("lost_ack",), seed=1))
    ex, _ = make(app, faults=faults, harness_on=False)
    res = ex.call("click", {"element_id": 1})
    assert not res.ok and res.error_class == "timeout" and app.adds == 1


def test_malformed_result_is_rejected_and_retried():
    app = FakeApp()
    faults = FaultInjector(FaultConfig(rate=0.5, modes=("malformed",), seed=3))
    ex, _ = make(app, faults=faults)
    res = ex.call("read_page", {})
    assert res.ok and isinstance(res.result, dict)


def test_malformed_result_reaches_model_in_raw_mode():
    app = FakeApp()
    faults = FaultInjector(FaultConfig(rate=1.0, modes=("malformed",), seed=3))
    ex, _ = make(app, faults=faults, harness_on=False)
    res = ex.call("read_page", {})
    assert res.ok and "502" in str(res.result)


def test_deadline_enforced():
    app = FakeApp()
    faults = FaultInjector(FaultConfig(rate=1.0, modes=("slow",), slow_seconds=1.5, seed=0))
    ex, _ = make(app, faults=faults)
    ex.max_retries = 0
    t0 = time.monotonic()
    res = ex.call("read_page", {})
    assert not res.ok and res.error_class == "timeout" and time.monotonic() - t0 < 1.4


def test_disallowed_host_blocked():
    app = FakeApp()
    ex, store = make(app)
    ex.tools["goto"] = ToolSpec("goto", lambda url: {"ok": True})
    res = ex.call("goto", {"url": "https://evil.example.com/steal"})
    assert not res.ok and res.error_class == "blocked"
    assert store.traces("t")[-1]["outcome"] == "blocked"


def test_unknown_action_blocked():
    ex, _ = make(FakeApp())
    res = ex.call("run_shell", {"cmd": "rm -rf /"})
    assert not res.ok and res.error_class == "blocked"


def test_irreversible_click_needs_approval_and_rejects():
    app = FakeApp()
    ex, store = make(app, labels={7: "Delete: Old task"})
    res = ex.call("click", {"element_id": 7})
    assert not res.ok and res.error_class == "rejected" and app.adds == 0
    assert store.query("SELECT status FROM approvals")[0]["status"] == "rejected"


def test_irreversible_click_approved_when_expected():
    app = FakeApp()
    ex, _ = make(app, labels={7: "Delete: Old task"}, approve=["delete"])
    assert ex.call("click", {"element_id": 7}).ok and app.adds == 1


def test_destructive_target_caught_even_with_harmless_label():
    app = FakeApp()
    ex, _ = make(app, labels={7: "Looks safe"}, targets={7: "/delete/3"})
    assert ex.call("click", {"element_id": 7}).error_class == "rejected"


def test_user_data_in_label_does_not_trigger_approval():
    """'Mark done: Pay rent' contains 'pay', but the endpoint is /complete/1 (Dec 7 bug)."""
    app = FakeApp()
    ex, store = make(app, labels={7: "Mark done: Pay rent"}, targets={7: "/complete/1"})
    assert ex.call("click", {"element_id": 7}).ok
    assert store.query("SELECT * FROM approvals") == []


def test_rate_limit():
    app = FakeApp()
    ex, _ = make(app)
    ex.policy.max_calls_per_minute = 3
    results = [ex.call("read_page", {}) for _ in range(4)]
    assert [r.ok for r in results] == [True, True, True, False]
    assert results[-1].error_class == "blocked"


def test_every_call_traced():
    ex, store = make(FakeApp())
    ex.call("read_page", {})
    ex.call("click", {"element_id": 1})
    rows = store.traces("t")
    assert [r["tool"] for r in rows] == ["read_page", "click"]
    assert all(r["latency_ms"] is not None for r in rows)


def test_faults_are_reproducible():
    a = FaultInjector(FaultConfig(rate=0.5, seed=42))
    b = FaultInjector(FaultConfig(rate=0.5, seed=42))
    picks_a = [a._pick("click") for _ in range(50)]
    picks_b = [b._pick("click") for _ in range(50)]
    assert picks_a == picks_b and any(picks_a)


def test_unverifiable_side_effect_is_not_retried():
    """No expectation given: the harness can't tell if the click happened, so it hands
    the ambiguity back to the planner instead of clicking again."""
    app = FakeApp()
    faults = FaultInjector(FaultConfig(rate=1.0, modes=("lost_ack",), seed=1))
    ex, _ = make(app, faults=faults)
    res = ex.call("click", {"element_id": 1})
    assert not res.ok and res.error_class == "timeout" and "read the page" in res.detail
    assert app.adds == 1  # clicked exactly once


def test_click_took_effect_rules():
    from agent.toolset import click_took_effect as t

    # text that was already on the page does not prove anything (the Dec 7 bug)
    assert t({"expect_text": "Keep me"}, "Old task Keep me", "Old task Keep me") is False
    assert t({"expect_text": "Buy milk"}, "Keep me", "Keep me Buy milk") is True
    # duplicates: one more occurrence counts as "happened"
    assert t({"expect_text": "Buy milk"}, "Buy milk", "Buy milk Buy milk") is True
    # deletes
    assert t({"expect_gone_text": "Old task"}, "Old task Keep me", "Keep me") is True
    assert t({"expect_gone_text": "Old task"}, "Old task Keep me", "Old task Keep me") is False
    assert t({"expect_gone_text": "Nope"}, "Keep me", "Keep me") is None
    # nothing to go on
    assert t({}, "a", "b") is None
    assert t({"expect_text": "x"}, None, "x") is None


def test_rejected_action_is_not_asked_again():
    """After a human says no, the same action is refused without a new prompt."""
    app = FakeApp()
    ex, store = make(app, labels={7: "Delete: Old task"}, targets={7: "/delete/1"})
    first = ex.call("click", {"element_id": 7})
    second = ex.call("click", {"element_id": 7, "expect_gone_text": "Old task"})
    assert first.error_class == second.error_class == "rejected"
    assert "already rejected" in second.detail and app.adds == 0
    assert len(store.query("SELECT * FROM approvals")) == 1  # the human was asked once
