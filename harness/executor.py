"""The harness executor: every tool call goes through here.

With the harness ON, a call gets:
  - guardrail checks (policy) and a human approval gate for irreversible actions
  - a hard deadline (timeout)
  - result validation (malformed results are treated as failures, not data)
  - retries with exponential backoff for retryable errors only
  - idempotency: a side-effecting action is never blindly re-run. After an
    ambiguous failure (timeout) it first checks whether the action already took
    effect, and a call with a known idempotency key returns the stored result.
  - one trace row per call in SQLite

With the harness OFF ("raw" mode) the same tools run once with no deadline,
no validation, no retries and no idempotency - a typical naive tool loop.
Guardrails and approvals stay ON in both modes: they are safety, not reliability.
"""

from __future__ import annotations

import hashlib
import json
import random
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Any, Callable

from harness.approvals import Approver
from harness.errors import RETRYABLE, ErrorClass, MalformedResult, ToolTimeout, classify
from harness.faults import FaultConfig, FaultInjector
from harness.policy import Policy
from store.db import Store


@dataclass
class ToolSpec:
    name: str
    fn: Callable[..., Any]
    side_effect: bool = False
    validate: Callable[[Any], bool] | None = None
    # snapshot(args) -> state captured once before the first attempt (e.g. page text)
    snapshot: Callable[[dict], Any] | None = None
    # verify(args, snapshot) -> True (already took effect), False (did not), None (can't tell)
    verify: Callable[[dict, Any], bool | None] | None = None


@dataclass
class ExecResult:
    ok: bool
    result: Any = None
    error_class: str | None = None
    attempts: int = 0
    detail: str = ""

    def for_model(self) -> str:
        """Compact text the planner sees."""
        if self.ok:
            return json.dumps(self.result, default=str)[:4000]
        return json.dumps({"error": self.error_class, "detail": self.detail[:300]})


@dataclass
class Executor:
    tools: dict[str, ToolSpec]
    policy: Policy
    store: Store
    approver: Approver
    run_id: str
    faults: FaultInjector = field(default_factory=lambda: FaultInjector(FaultConfig.off()))
    harness_on: bool = True
    timeout_s: float = 3.0
    max_retries: int = 2
    backoff_base_s: float = 0.25
    context_fn: Callable[[str, dict], dict] | None = None
    step: int = 0
    # Actions a human already rejected in this run. Asking again would wear the human
    # down until they approve just to stop the prompts, so repeats are refused in code.
    _rejected: set[str] = field(default_factory=set, repr=False)
    # One worker thread: browser libraries (Playwright sync) must stay on one thread,
    # and a dedicated worker lets us enforce deadlines from the calling thread.
    _pool: ThreadPoolExecutor = field(
        default_factory=lambda: ThreadPoolExecutor(max_workers=1, thread_name_prefix="tools"),
        repr=False,
    )

    # -- helpers ---------------------------------------------------------------
    def _idem_key(self, tool: str, args: dict) -> str:
        raw = json.dumps([self.run_id, self.step, tool, args], sort_keys=True, default=str)
        return hashlib.sha256(raw.encode()).hexdigest()[:24]

    def _run_on_worker(self, fn: Callable[[], Any], deadline: float | None) -> Any:
        future = self._pool.submit(fn)
        try:
            return future.result(timeout=deadline)
        except FutureTimeout as exc:
            raise ToolTimeout(f"deadline of {deadline}s exceeded") from exc

    def _trace(self, tool: str, args: dict, key: str | None, res: ExecResult,
               started: float, faults_before: int, outcome: str) -> None:
        self.store.add_trace(
            run_id=self.run_id, step=self.step, tool=tool, args=args, idem_key=key,
            outcome=outcome, error_class=res.error_class, attempts=res.attempts,
            latency_ms=round((time.monotonic() - started) * 1000, 1),
            faults=self.faults.injected[faults_before:], detail=res.detail[:500],
        )

    # -- main entry --------------------------------------------------------------
    def call(self, tool: str, args: dict) -> ExecResult:
        self.step += 1
        started = time.monotonic()
        faults_before = len(self.faults.injected)
        spec = self.tools.get(tool)
        context = self.context_fn(tool, args) if self.context_fn else {}

        # 1. guardrails (always on)
        decision = self.policy.check(tool, args, context)
        if not decision.allowed:
            res = ExecResult(False, error_class=ErrorClass.BLOCKED.value, detail=decision.reason)
            self._trace(tool, args, None, res, started, faults_before, "blocked")
            return res
        if spec is None:
            res = ExecResult(False, error_class=ErrorClass.FATAL.value, detail=f"unknown tool {tool}")
            self._trace(tool, args, None, res, started, faults_before, "error")
            return res

        # 2. human approval for irreversible actions (always on)
        if decision.needs_approval:
            if decision.reason in self._rejected:
                res = ExecResult(False, error_class=ErrorClass.REJECTED.value,
                                 detail=f"already rejected by the human in this run, not asking again: "
                                        f"{decision.reason}. Do not retry this action.")
                self._trace(tool, args, None, res, started, faults_before, "rejected")
                return res
            if not self.approver.decide(self.run_id, tool, args, decision.reason):
                self._rejected.add(decision.reason)
                res = ExecResult(False, error_class=ErrorClass.REJECTED.value,
                                 detail=f"human rejected: {decision.reason}. Do not retry this action.")
                self._trace(tool, args, None, res, started, faults_before, "rejected")
                return res

        res, key = (self._call_harnessed(spec, args) if self.harness_on
                    else (self._call_raw(spec, args), None))
        self._trace(tool, args, key, res, started, faults_before, "ok" if res.ok else "error")
        return res

    # -- harness OFF ---------------------------------------------------------------
    def _call_raw(self, spec: ToolSpec, args: dict) -> ExecResult:
        try:
            result, _ = self._run_on_worker(lambda: self.faults.call(spec.name, spec.fn, args), None)
            return ExecResult(True, result=result, attempts=1)
        except Exception as exc:  # noqa: BLE001 - raw mode surfaces everything as-is
            return ExecResult(False, error_class=classify(exc).value, attempts=1, detail=str(exc))

    # -- harness ON ----------------------------------------------------------------
    def _call_harnessed(self, spec: ToolSpec, args: dict) -> tuple[ExecResult, str | None]:
        key = self._idem_key(spec.name, args) if spec.side_effect else None
        if key is not None:
            cached = self.store.idem_get(key)
            if cached is not None:
                return ExecResult(True, result=cached, attempts=0, detail="idempotent replay"), key

        before = None
        if spec.side_effect and spec.snapshot is not None:
            try:
                before = self._run_on_worker(lambda: spec.snapshot(args), self.timeout_s)
            except Exception:  # noqa: BLE001 - no snapshot means verification can't decide
                before = None

        last_error: ErrorClass = ErrorClass.FATAL
        last_detail = ""
        attempts = 0
        for attempt in range(self.max_retries + 1):
            attempts = attempt + 1
            try:
                result, _ = self._run_on_worker(
                    lambda: self.faults.call(spec.name, spec.fn, args), self.timeout_s
                )
                if spec.validate is not None and not spec.validate(result):
                    raise MalformedResult(f"{spec.name} returned an invalid result")
                if key is not None:
                    self.store.idem_put(key, result)
                return ExecResult(True, result=result, attempts=attempts), key
            except Exception as exc:  # noqa: BLE001 - classified below
                last_error = classify(exc)
                last_detail = str(exc)

            # Ambiguous failure on a side effect: did it happen anyway?
            if spec.side_effect and last_error == ErrorClass.TIMEOUT:
                took_effect: bool | None = None
                if spec.verify is not None:
                    try:
                        took_effect = self._run_on_worker(lambda: spec.verify(args, before), self.timeout_s)
                    except Exception:  # noqa: BLE001 - verification failure means "unknown"
                        took_effect = None
                if took_effect is True:
                    result = {"ok": True, "verified_after": last_error.value}
                    self.store.idem_put(key, result)
                    return ExecResult(True, result=result, attempts=attempts,
                                      detail="verified after ambiguous failure"), key
                if took_effect is None:
                    # Never blind-retry a side effect we can't verify: hand it back.
                    return ExecResult(False, error_class=last_error.value, attempts=attempts,
                                      detail="action may or may not have happened; "
                                             "read the page before trying again"), key

            if last_error not in RETRYABLE or attempt == self.max_retries:
                break
            time.sleep(self.backoff_base_s * (2 ** attempt) + random.uniform(0, 0.05))

        return ExecResult(False, error_class=last_error.value, attempts=attempts, detail=last_detail), key

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
