"""Deterministic selection of the failed run an automatic entry should analyse."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from ci_context.github.jobs import FAILURE_CONCLUSIONS
from ci_context.models import WorkflowRunInfo


@dataclass
class RunSelection:
    """The newest failed run plus the less-recent failures as tips."""

    selected: WorkflowRunInfo | None
    candidates: list[WorkflowRunInfo] = field(default_factory=list)


def _sort_key(run: WorkflowRunInfo) -> tuple[datetime, int]:
    # The API normally returns newest-first, but relying on that makes the
    # selection depend on pagination order. An explicit key keeps the choice
    # deterministic even when a caller hands us runs in any order.
    return (run.created_at, run.id)


def select_latest_failed_run(runs: list[WorkflowRunInfo]) -> RunSelection:
    """Pick the newest run whose conclusion counts as a failure."""
    failed = [run for run in runs if run.conclusion in FAILURE_CONCLUSIONS]
    failed.sort(key=_sort_key, reverse=True)
    if not failed:
        return RunSelection(selected=None)
    return RunSelection(selected=failed[0], candidates=failed[1:])
