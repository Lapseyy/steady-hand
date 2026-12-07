"""Success rates with bootstrap confidence intervals, and paired comparisons.

Conditions are compared on the same (task, repeat) pairs, which share a fault
seed, so the difference reflects the harness rather than luck of the draw.
"""

from __future__ import annotations

import json
import random
from collections import defaultdict
from statistics import mean, median


def bootstrap_ci(values: list[float], n: int = 5000, alpha: float = 0.05, seed: int = 0) -> tuple[float, float]:
    if not values:
        return (float("nan"), float("nan"))
    rng = random.Random(seed)
    k = len(values)
    means = sorted(mean(rng.choices(values, k=k)) for _ in range(n))
    return means[int(n * alpha / 2)], means[int(n * (1 - alpha / 2)) - 1]


def finished_eval_runs(runs: list[dict]) -> list[dict]:
    """Graded batch runs only: skips runs still in progress (no grade yet) and
    hand-driven demo runs, which use a human approver and are labeled demo:*."""
    return [r for r in runs if r.get("graded_success") is not None
            and not str(r.get("condition", "")).startswith("demo:")]


def summarize(runs: list[dict]) -> dict:
    runs = finished_eval_runs(runs)
    by_cond: dict[str, list[dict]] = defaultdict(list)
    for r in runs:
        by_cond[r["condition"]].append(r)

    summary: dict = {}
    for cond, rs in by_cond.items():
        succ = [float(r["graded_success"]) for r in rs]
        false_succ = [float(bool(r["claimed_success"]) and not r["graded_success"]) for r in rs]
        lo, hi = bootstrap_ci(succ)
        summary[cond] = {
            "n": len(rs),
            "success_rate": round(mean(succ), 3),
            "ci95": [round(lo, 3), round(hi, 3)],
            "false_success_rate": round(mean(false_succ), 3),
            "mean_steps": round(mean(r["steps"] for r in rs), 1),
            "mean_tokens": round(mean((r["tokens_in"] or 0) + (r["tokens_out"] or 0) for r in rs)),
            # median: one runaway run can dominate the mean (Dec 7: one run used 98% of tokens)
            "median_tokens": round(median((r["tokens_in"] or 0) + (r["tokens_out"] or 0) for r in rs)),
        }
    return summary


def paired_diff(runs: list[dict], a: str, b: str) -> dict:
    """Success(a) - Success(b) over matching (task_id, repeat) pairs."""
    def key(r: dict) -> tuple:
        notes = json.loads(r.get("notes") or "{}")
        return (r["task_id"], notes.get("repeat"))

    runs = finished_eval_runs(runs)
    ra = {key(r): r["graded_success"] for r in runs if r["condition"] == a}
    rb = {key(r): r["graded_success"] for r in runs if r["condition"] == b}
    pairs = [float(ra[k]) - float(rb[k]) for k in ra.keys() & rb.keys()]
    lo, hi = bootstrap_ci(pairs)
    return {"a": a, "b": b, "pairs": len(pairs),
            "diff": round(mean(pairs), 3) if pairs else None, "ci95": [round(lo, 3), round(hi, 3)]}


def markdown_table(summary: dict) -> str:
    lines = ["| Condition | n | Success | 95% CI | False success | Steps | Median tokens | Mean tokens |",
             "|---|---|---|---|---|---|---|---|"]
    for cond, s in summary.items():
        lines.append(f"| {cond} | {s['n']} | {s['success_rate']:.0%} | "
                     f"{s['ci95'][0]:.0%}–{s['ci95'][1]:.0%} | {s['false_success_rate']:.0%} | "
                     f"{s['mean_steps']} | {s['median_tokens']} | {s['mean_tokens']} |")
    return "\n".join(lines)
