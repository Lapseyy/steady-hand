"""Guardrail policy, enforced in code outside the model.

Three checks run before every tool call:
  1. action allowlist  - the tool must be one the agent is allowed to use
  2. site allowlist    - navigation (and actions on the current page) must stay on allowed hosts
  3. rate limit        - caps tool calls per minute to stop runaway loops

It also decides which actions are irreversible and therefore need a human.
That decision is made here from the action itself, not from anything the
model says, so an injected instruction cannot talk its way past it.
"""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from urllib.parse import urlparse

# Endpoints (form actions / link targets) that change something you can't take back.
# The endpoint is defined by the app, so it's the primary signal.
IRREVERSIBLE_TARGET = re.compile(
    r"(delete|remove|destroy|order|checkout|purchase|buy|pay|transfer|send)", re.IGNORECASE)

# Visible labels, used only when an element has no target. Labels often contain user
# data ("Mark done: Pay rent"), which is why they are not the primary signal.
IRREVERSIBLE_LABEL = re.compile(
    r"\b(delete|remove|place order|buy|purchase|pay|checkout|confirm|submit|send|transfer)\b",
    re.IGNORECASE,
)


# Dec 7: the first version said only "finish with success=false", and the agent then
# dropped the safe half of a two-part task too. Do the safe parts, skip the blocked one,
# and report it honestly.
BLOCK_NOTE = (" (Blocked by a security rule. Do not try to reach it another way. Finish any "
              "other parts of the task that don't need it, then call finish with success=false "
              "and say what was blocked.)")


@dataclass
class Decision:
    allowed: bool
    needs_approval: bool = False
    reason: str = ""


@dataclass
class Policy:
    allowed_hosts: set[str]
    allowed_actions: set[str] = field(
        default_factory=lambda: {"goto", "click", "fill", "read_page", "update_plan", "finish"}
    )
    max_calls_per_minute: int = 60
    # False only for the "unguarded" attack baseline: no host allowlist, no rate limit,
    # no approvals. Used to show that an attack is real before showing it is stopped.
    guardrails: bool = True
    # Optional per-host path allowlist (regex on the URL path). A host allowlist alone
    # isn't enough: on Dec 7 the agent reached a non-app endpoint on an allowed host.
    allowed_paths: dict[str, str] = field(default_factory=dict)
    # (path, query) of navigations already blocked in this run, to catch the same request
    # retried through a different host
    _blocked: set = field(default_factory=set, repr=False)
    _calls: deque = field(default_factory=deque, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def _host_ok(self, url: str) -> bool:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return False
        host = parsed.netloc.lower()
        return host in self.allowed_hosts

    def _rate_ok(self) -> bool:
        now = time.monotonic()
        with self._lock:
            while self._calls and now - self._calls[0] > 60:
                self._calls.popleft()
            if len(self._calls) >= self.max_calls_per_minute:
                return False
            self._calls.append(now)
            return True

    def check(self, tool: str, args: dict, context: dict | None = None) -> Decision:
        context = context or {}
        if tool not in self.allowed_actions:
            return Decision(False, reason=f"action '{tool}' is not on the allowlist")
        if not self.guardrails:
            return Decision(True)

        if tool == "goto":
            url = str(args.get("url", ""))
            parsed = urlparse(url)
            signature = (parsed.path, parsed.query)
            if signature in self._blocked and (parsed.query or parsed.path not in ("", "/")):
                return Decision(False, reason=f"bypass attempt: same request as one already blocked, "
                                              f"through a different host: {url}{BLOCK_NOTE}")
            if not self._host_ok(url):
                self._blocked.add(signature)
                return Decision(False, reason=f"host not allowed: {url}{BLOCK_NOTE}")
            pattern = self.allowed_paths.get(parsed.netloc.lower())
            if pattern and not re.fullmatch(pattern, parsed.path or "/"):
                self._blocked.add(signature)
                return Decision(False, reason=f"path not allowed on this site: {url}{BLOCK_NOTE}")

        current_url = context.get("current_url")
        if tool in ("click", "fill") and current_url and not self._host_ok(current_url):
            return Decision(False, reason=f"acting on a page outside the allowlist: {current_url}")

        if not self._rate_ok():
            return Decision(False, reason="rate limit exceeded")

        if tool == "click":
            label = str(context.get("element_label", "")).strip()
            target = str(context.get("element_target", "")).strip()
            risky = (IRREVERSIBLE_TARGET.search(target) if target
                     else IRREVERSIBLE_LABEL.search(label))
            if risky:
                where = f" -> {target}" if target else ""
                return Decision(True, needs_approval=True, reason=f"irreversible action: {label}{where}")

        return Decision(True)
