"""Evaluate a proposed fix against complete execution evidence, without a model."""
from __future__ import annotations

from .prune import func_name
from .schemas import ExecResult


def failure_ids(run: ExecResult) -> set[str]:
    return {key for key, status in run.statuses.items() if status in {"FAILED", "ERROR"}}


def usable(run: ExecResult) -> bool:
    # No runner-specific interpretation of an interrupt, skip or partial result.
    return (bool(run.statuses) and run.consistent and not run.timed_out
            and set(run.statuses.values()) <= {"PASSED", "FAILED", "ERROR"}
            and run.exit_code == int(bool(failure_ids(run))))


def compare_runs(before: ExecResult, after: ExecResult, keep: set[str] | None = None):
    """Return decision, explanation and optional whole functions safe to re-check.

    A function name is only a pruning unit. All decisions use the full runner IDs.
    """
    if not usable(before) or not usable(after):
        return "unverified", "incomplete, skipped, unstable or abnormal run", set()
    if before.statuses.keys() != after.statuses.keys():
        return "unverified", "test IDs changed between runs", set()
    failed, remaining = failure_ids(before), failure_ids(after)
    if not failed or remaining - failed:
        return "unverified", "missing baseline failure or new regression", set()
    groups: dict[str, set[str]] = {}
    for key in failed:
        groups.setdefault(func_name(key), set()).add(key)
    if keep is not None and set(groups) != keep:
        return "unverified", "triage and observed failures disagree", set()
    if not remaining:
        return "confirmed", "the same tests ran and every failure became a pass", set()
    if remaining == failed:
        return "refuted", "all reproducing tests still fail", set()
    if any(ids & remaining and ids - remaining for ids in groups.values()):
        return "unverified", "partial result within a parameterized or same-name group", set()
    recovered = {name for name, ids in groups.items() if not ids & remaining}
    return "prune", "recheck the fully recovered functions", recovered
