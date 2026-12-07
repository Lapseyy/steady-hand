"""Fault injector: sits between the executor and the real tools.

Faults are drawn from a seeded RNG so runs are reproducible. Each mode models a
failure seen in real deployments:

  timeout     the call hangs and never answers (raised as ToolTimeout)
  lost_ack    the action really happens, but the response is lost (timeout AFTER
              the side effect) - the case that causes duplicate orders on blind retry
  slow        the call answers, but late
  malformed   the call returns garbage instead of a valid result
  crash       the tool process dies mid-call
  stale       a page read returns the previous snapshot instead of the current one
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from harness.errors import ToolTimeout, TransientError

ALL_MODES = ("timeout", "lost_ack", "slow", "malformed", "crash", "stale")

# Which faults make sense for which tools.
APPLICABLE = {
    "goto": ("timeout", "slow", "crash"),
    "click": ("timeout", "lost_ack", "slow", "crash"),
    "fill": ("timeout", "slow", "crash"),
    "read_page": ("timeout", "slow", "malformed", "stale", "crash"),
}


@dataclass
class FaultConfig:
    rate: float = 0.0                     # probability that any given call is faulted
    modes: tuple[str, ...] = ALL_MODES
    slow_seconds: float = 4.0
    timeout_seconds: float = 0.2          # how long a simulated hang takes before it surfaces
    seed: int = 0

    @classmethod
    def off(cls) -> "FaultConfig":
        return cls(rate=0.0)


@dataclass
class FaultInjector:
    config: FaultConfig
    injected: list[dict] = field(default_factory=list)
    _rng: random.Random = field(init=False, repr=False)
    _last: dict[str, Any] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self._rng = random.Random(self.config.seed)

    def _pick(self, tool: str) -> str | None:
        if self.config.rate <= 0:
            return None
        if self._rng.random() >= self.config.rate:
            return None
        options = [m for m in APPLICABLE.get(tool, ()) if m in self.config.modes]
        return self._rng.choice(options) if options else None

    def call(self, tool: str, fn: Callable[..., Any], args: dict) -> tuple[Any, str | None]:
        """Run fn(**args) with a possible fault. Returns (result, fault_name)."""
        fault = self._pick(tool)
        if fault:
            self.injected.append({"tool": tool, "fault": fault, "ts": time.time()})

        if fault == "timeout":
            time.sleep(self.config.timeout_seconds)
            raise ToolTimeout(f"{tool} timed out (injected)")
        if fault == "crash":
            raise TransientError(f"{tool} process crashed (injected)")
        if fault == "slow":
            time.sleep(self.config.slow_seconds)
        if fault == "stale" and tool in self._last:
            return self._last[tool], fault

        result = fn(**args)

        if fault == "lost_ack":
            # the side effect happened; the caller just never hears about it
            raise ToolTimeout(f"{tool} response lost after the action ran (injected)")
        if fault == "malformed":
            return "<html><body>502 Bad Gateway</body></html>", fault

        self._last[tool] = result
        return result, fault
