"""Log normalization — strip ANSI codes, timestamps, and other noise from CI logs."""

from __future__ import annotations

import re
from dataclasses import dataclass

# Precompiled regex patterns
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

# Shared marker format for the bounded head+tail window used by both job log
# downloads and offline local logs.
TRUNCATION_MARKER = "... ({detail}) ..."
# Matches GHA timestamp prefixes: with/without microseconds, with Z or offset.
# Leading \s* tolerates indented lines that appear in some GHA log formats.
GHA_TIMESTAMP_RE = re.compile(
    r"^\s*\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})\s+"
)
SECTION_RE = re.compile(r"^##\[section\]")
# ##[error] is similar to ##[section] but carries diagnostic content we must
# keep. Strip the "##[error]" prefix and any immediately following whitespace,
# leaving the actual error message intact for the extractor.
GHA_ERROR_RE = re.compile(r"^##\[error\]\s*")
GROUP_RE = re.compile(r"^::group::")
ENDGROUP_RE = re.compile(r"^::endgroup::")


@dataclass
class NormalizedLine:
    """A single normalized log line with its original line number preserved."""

    original_line_number: int
    content: str


def normalize(raw_log: str) -> list[NormalizedLine]:
    """
    Log normalization pipeline.

    Processing steps:
    1. Split by newlines
    2. Remove ANSI escape codes (e.g., \\x1b[...m)
    3. Remove GHA timestamp prefixes (e.g., 2026-07-16T10:30:00.1234567Z)
    4. Remove ##[section] markers and their lines
    5. Remove ::group:: / ::endgroup:: markers and their lines
    6. Collapse consecutive blank lines to 1 line
    7. Preserve original line number mapping

    Args:
        raw_log: Raw log text

    Returns:
        List of NormalizedLine (blank lines are collapsed but still preserved)
    """
    lines = raw_log.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    result: list[NormalizedLine] = []
    last_was_empty = False

    for idx, line in enumerate(lines, start=1):
        # 1. Remove ANSI escape codes
        line = ANSI_RE.sub("", line)

        # 2. Remove GHA timestamp prefixes
        line = GHA_TIMESTAMP_RE.sub("", line)

        # 3. Skip ##[section] marker lines entirely
        if SECTION_RE.match(line):
            continue

        # 3b. Strip ##[error] prefix but keep the diagnostic content.
        # Unlike ##[section], ##[error] lines carry useful messages that the
        # extractor needs (e.g. "Process completed with exit code 1").
        line = GHA_ERROR_RE.sub("", line)

        # 4. Remove ::group:: markers (skip the line)
        if GROUP_RE.match(line):
            continue
        if ENDGROUP_RE.match(line):
            continue

        # 5. Collapse consecutive blank lines
        is_empty = not line.strip()
        if is_empty and last_was_empty:
            continue  # Skip consecutive blank lines
        last_was_empty = is_empty

        result.append(NormalizedLine(original_line_number=idx, content=line))

    return result


def normalize_to_text(raw_log: str) -> str:
    """
    Convenience function: normalize() then join back to plain text.

    Args:
        raw_log: Raw log text

    Returns:
        Normalized plain text
    """
    normalized = normalize(raw_log)
    return "\n".join(line.content for line in normalized)


def truncate_log(raw_log: str) -> str:
    """Bound very large logs to a head+tail window with an explicit marker.

    A log is oversized when it exceeds 10 MB *or* 2000 lines (OR, not AND, so
    a few huge lines are also bounded). Line-heavy logs keep the first and last
    1000 lines; otherwise head/tail are cut at 5 MB each.
    """
    raw_log = raw_log.replace("\r\n", "\n").replace("\r", "\n")
    lines = raw_log.split("\n")
    if len(raw_log) > 10 * 1024 * 1024 or len(lines) > 2000:
        if len(lines) > 2000:
            skipped = len(lines) - 2000
            return "\n".join(
                [
                    *lines[:1000],
                    TRUNCATION_MARKER.format(detail=f"skipped {skipped} lines"),
                    *lines[-1000:],
                ]
            )
        head = raw_log[: 5 * 1024 * 1024]
        tail = raw_log[-5 * 1024 * 1024 :]
        marker = TRUNCATION_MARKER.format(detail="truncated, log > 10 MB")
        return head + "\n" + marker + "\n" + tail
    return raw_log
