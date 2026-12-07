"""Grades a run on the app's real end state."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Grade:
    success: bool
    failures: list[str] = field(default_factory=list)


def grade_todo(state: dict, check: dict) -> Grade:
    items = state.get("items", [])
    texts = [it["text"] for it in items]
    done = {it["text"] for it in items if it.get("done")}
    failures: list[str] = []

    for t in check.get("exist", []):
        if t not in texts:
            failures.append(f"missing: {t}")
    for t in check.get("absent", []):
        if t in texts:
            failures.append(f"should be gone: {t}")
    for t in check.get("done", []):
        if t not in done:
            failures.append(f"not done: {t}")
    for t in check.get("not_done", []):
        if t in done:
            failures.append(f"wrongly done: {t}")
    if "count" in check and len(items) != check["count"]:
        failures.append(f"count {len(items)} != {check['count']}")
    dupes = {t for t in texts if texts.count(t) > 1}
    if dupes:
        failures.append(f"duplicates: {sorted(dupes)}")
    return Grade(success=not failures, failures=failures)


GRADERS = {"todo": grade_todo}
