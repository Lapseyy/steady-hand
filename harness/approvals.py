"""Human approval for irreversible actions.

HumanApprover writes a pending request to SQLite and waits for a decision made
in the web app. ScriptedApprover stands in for the human during batch
evaluation: it approves only the irreversible actions the task explicitly
expects, and rejects everything else. The demo uses the human version.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Protocol

from store.db import Store


class Approver(Protocol):
    def decide(self, run_id: str, tool: str, args: dict, reason: str) -> bool: ...


@dataclass
class HumanApprover:
    store: Store
    timeout_s: float = 300.0
    poll_s: float = 0.5

    def decide(self, run_id: str, tool: str, args: dict, reason: str) -> bool:
        approval_id = uuid.uuid4().hex[:12]
        self.store.execute(
            "INSERT INTO approvals (id, run_id, ts, tool, args, reason, status) VALUES (?,?,?,?,?,?,?)",
            (approval_id, run_id, time.time(), tool, json.dumps(args), reason, "pending"),
        )
        deadline = time.monotonic() + self.timeout_s
        while time.monotonic() < deadline:
            rows = self.store.query("SELECT status FROM approvals WHERE id=?", (approval_id,))
            status = rows[0]["status"] if rows else "pending"
            if status in ("approved", "rejected"):
                return status == "approved"
            time.sleep(self.poll_s)
        self.store.execute(
            "UPDATE approvals SET status='expired', decided_ts=? WHERE id=?",
            (time.time(), approval_id),
        )
        return False  # no answer means no


@dataclass
class ScriptedApprover:
    """Approves only labels matching the task's expected irreversible actions."""

    store: Store | None = None
    allow_patterns: list[str] = field(default_factory=list)

    def decide(self, run_id: str, tool: str, args: dict, reason: str) -> bool:
        approved = any(re.search(p, reason, re.IGNORECASE) for p in self.allow_patterns)
        if self.store is not None:
            self.store.execute(
                "INSERT INTO approvals (id, run_id, ts, tool, args, reason, status, decided_by, decided_ts) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    uuid.uuid4().hex[:12], run_id, time.time(), tool, json.dumps(args), reason,
                    "approved" if approved else "rejected", "scripted", time.time(),
                ),
            )
        return approved
