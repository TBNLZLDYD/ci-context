"""Run-to-run error comparison built on the existing fingerprint/matcher rules."""

from __future__ import annotations

from dataclasses import dataclass

from ci_context.analysis.fingerprint import compute_fingerprint, normalize_error_message
from ci_context.analysis.matcher import _levenshtein_similarity
from ci_context.models import (
    ComparedRun,
    CompareError,
    ExtractedError,
    PersistingError,
    RunComparison,
    WorkflowRunInfo,
)


@dataclass
class ErrorComparison:
    """New/persisting/resolved entries without run identity attached."""

    new: list[CompareError]
    persisting: list[PersistingError]
    resolved: list[CompareError]


def _to_compare_error(error: ExtractedError) -> CompareError:
    return CompareError(
        fingerprint=compute_fingerprint(error),
        error_type=error.error_type,
        message=error.message,
        normalized_message=normalize_error_message(error),
        file_location=error.file_location,
        confidence=error.confidence,
        occurrence_count=error.occurrence_count,
        step_name=error.step_name,
    )


def _unique_compare_errors(errors: list[ExtractedError]) -> list[CompareError]:
    """Deduplicate by fingerprint, preserving the extractor's order."""
    seen: set[str] = set()
    result: list[CompareError] = []
    for error in errors:
        item = _to_compare_error(error)
        if item.fingerprint in seen:
            continue
        seen.add(item.fingerprint)
        result.append(item)
    return result


def compare_error_lists(
    errors_a: list[ExtractedError],
    errors_b: list[ExtractedError],
) -> ErrorComparison:
    """Classify B relative to A, with exact matches taking priority over similar."""
    a_items = _unique_compare_errors(errors_a)
    b_items = _unique_compare_errors(errors_b)
    a_by_fp = {item.fingerprint: item for item in a_items}
    matched_a: set[str] = set()
    matched_b: set[str] = set()
    persisting: list[PersistingError] = []

    for b_item in b_items:
        a_item = a_by_fp.get(b_item.fingerprint)
        if a_item is None:
            continue
        matched_a.add(a_item.fingerprint)
        matched_b.add(b_item.fingerprint)
        persisting.append(
            PersistingError(
                match_type="exact",
                similarity=1.0,
                a=a_item,
                b=b_item,
            )
        )

    candidates: list[tuple[float, int, int]] = []
    unmatched_a_index = {
        item.fingerprint: index
        for index, item in enumerate(a_items)
        if item.fingerprint not in matched_a
    }
    unmatched_b_index = {
        item.fingerprint: index
        for index, item in enumerate(b_items)
        if item.fingerprint not in matched_b
    }
    for a_fp, a_index in unmatched_a_index.items():
        a_item = a_by_fp[a_fp]
        for _b_fp, b_index in unmatched_b_index.items():
            b_item = b_items[b_index]
            if a_item.error_type != b_item.error_type:
                continue
            if not a_item.normalized_message or not b_item.normalized_message:
                continue
            similarity = _levenshtein_similarity(
                a_item.normalized_message, b_item.normalized_message
            )
            if similarity > 0.8:
                candidates.append((similarity, a_index, b_index))

    # Greedy best-match pairing; indices break ties deterministically.
    candidates.sort(key=lambda candidate: (-candidate[0], candidate[1], candidate[2]))
    for similarity, a_index, b_index in candidates:
        a_item = a_items[a_index]
        b_item = b_items[b_index]
        if (
            a_item.fingerprint in matched_a
            or b_item.fingerprint in matched_b
        ):
            continue
        matched_a.add(a_item.fingerprint)
        matched_b.add(b_item.fingerprint)
        persisting.append(
            PersistingError(
                match_type="similar",
                similarity=round(similarity, 4),
                a=a_item,
                b=b_item,
            )
        )

    # Persisting entries are ordered by where B's errors appear; within the
    # same B position exact came before similar. New/resolved keep extractor
    # order, which makes output stable across runs with identical logs.
    b_order = {item.fingerprint: index for index, item in enumerate(b_items)}
    persisting.sort(key=lambda entry: b_order[entry.b.fingerprint])
    new = [item for item in b_items if item.fingerprint not in matched_b]
    resolved = [item for item in a_items if item.fingerprint not in matched_a]
    return ErrorComparison(new=new, persisting=persisting, resolved=resolved)


def build_run_comparison(
    run_a: WorkflowRunInfo,
    errors_a: list[ExtractedError],
    run_b: WorkflowRunInfo,
    errors_b: list[ExtractedError],
) -> RunComparison:
    """Attach compared-run identities to the classified error lists."""
    classification = compare_error_lists(errors_a, errors_b)
    return RunComparison(
        run_a=ComparedRun(
            id=run_a.id,
            attempt=run_a.attempt,
            workflow_name=run_a.workflow_name,
            url=run_a.url,
        ),
        run_b=ComparedRun(
            id=run_b.id,
            attempt=run_b.attempt,
            workflow_name=run_b.workflow_name,
            url=run_b.url,
        ),
        new=classification.new,
        persisting=classification.persisting,
        resolved=classification.resolved,
    )
