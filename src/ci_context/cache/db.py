"""SQLite cache — store error fingerprints and run metadata to reduce API calls.

Cache layout (four tables):

* ``fingerprints`` — one row per unique 16-char fingerprint.  Carries the
  normalised message so we can reconstruct a synthetic ExtractedError without
  re-running the extractor (useful for future "list known failures" UX).
* ``fingerprint_occurrences`` — where each fingerprint was seen, per workflow
  attempt.  ``UNIQUE(fingerprint, run_id, attempt, repo)`` makes one row = one
  (run, attempt, fp) pair even when the extractor re-observes the same error
  in the same run.
* ``history_scans`` — whether a run attempt was scanned completely.  It is the
  source of truth for cache hits and the TTL anchor: partial scans never count
  as a hit, and zero-error runs still get a complete row.
* ``run_metadata`` — serialised WorkflowRunInfo keyed by (run_id, repo) so the
  next invocation can short-circuit ``get_run``.

TTL strategy: *lazy* expiry.  History reads join ``history_scans`` and only
accept complete scans whose ``scanned_at`` is within 7 days; run metadata keeps
using its own ``created_at``.  The CLI is short-lived and single-process — a
background sweeper would add complexity for no real benefit.  Users who want
to reclaim disk space can call :func:`purge_expired` explicitly.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from ci_context.analysis.matcher import HistoricalOccurrence
from ci_context.models import (
    PatternAggregate,
    PatternCoverage,
    PatternReport,
    WorkflowRunInfo,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: SQLite ``datetime('now', '-N days')`` window.  Seven days keeps the cache
#: useful across a working week while bounding the on-disk footprint.
CACHE_TTL_DAYS = 7

#: Bump when the cache schema stops being backward compatible.  The cache is
#: disposable performance data, so an old version is dropped and rebuilt
#: instead of carrying a multi-step migration forever.
CACHE_SCHEMA_VERSION = 3

#: SQLite's ``datetime('now')`` produces a space-separated "YYYY-MM-DD HH:MM:SS"
#: timestamp.  We use it as the canonical created_at format because it sorts
#: lexicographically and round-trips through ``datetime('now', '-N days')``
#: arithmetic without any conversion glue.
_SQLITE_NOW = "datetime('now')"

_SINCE_RE = re.compile(r"^(\d+)d$")
_MAX_SINCE_DAYS = 3650


def parse_since_days(value: str) -> int:
    """Parse a ``--since`` duration such as ``7d`` into a positive day count."""
    match = _SINCE_RE.fullmatch(value.strip())
    if match is None:
        raise ValueError(f"Invalid --since duration {value!r}; expected a form like 7d or 14d")
    days = int(match.group(1))
    if days < 1 or days > _MAX_SINCE_DAYS:
        raise ValueError(
            f"--since must be between 1 and {_MAX_SINCE_DAYS} days, got {value!r}"
        )
    return days


def _scan_timestamp_to_iso_z(value: str | None) -> str | None:
    """Normalize SQLite's space-separated UTC timestamp for stable JSON."""
    if value is None:
        return None
    return value.replace(" ", "T") + "Z"


def aggregate_patterns(
    repo: str,
    *,
    workflow_file: str | None = None,
    since: str | None = None,
) -> PatternReport:
    """Aggregate fresh complete scans into the cache-only ``gh patterns`` view.

    Occurrence counts are one per ``(run, attempt, fingerprint)`` row, which
    the schema's UNIQUE constraint already guarantees. The query never touches
    the network; callers that want fresh data must populate the cache first.
    """
    since_days = parse_since_days(since) if since is not None else None
    scan_cutoff = f"-{CACHE_TTL_DAYS} days"
    scan_clauses = [
        "s.repo = :repo",
        "s.status = 'complete'",
        "s.scanned_at >= datetime('now', :scan_cutoff)",
    ]
    params: dict[str, object] = {"repo": repo, "scan_cutoff": scan_cutoff}
    if workflow_file:
        scan_clauses.append("s.workflow_file = :workflow")
        params["workflow"] = workflow_file

    join_filter = " AND ".join(scan_clauses)
    occurrence_clauses = [join_filter]
    if since_days is not None:
        occurrence_clauses.append("datetime(o.timestamp) >= datetime('now', :since_cutoff)")
        params["since_cutoff"] = f"-{since_days} days"
    occurrence_filter = " AND ".join(occurrence_clauses)

    with get_connection() as conn:
        scan_row = conn.execute(
            f"""
            SELECT COUNT(*), MIN(s.scanned_at), MAX(s.scanned_at)
            FROM history_scans s
            WHERE {join_filter}
            """,
            params,
        ).fetchone()
        occurrence_row = conn.execute(
            f"""
            SELECT MIN(o.timestamp), MAX(o.timestamp)
            FROM fingerprint_occurrences o
            JOIN history_scans s
              ON s.repo = o.repo AND s.run_id = o.run_id AND s.attempt = o.attempt
            WHERE {occurrence_filter}
            """,
            params,
        ).fetchone()
        rows = conn.execute(
            f"""
            SELECT
                o.fingerprint,
                COALESCE(f.error_type, ''),
                COALESCE(f.normalized_message, ''),
                COUNT(*) AS occurrence_count,
                COUNT(DISTINCT o.run_id) AS run_count,
                MIN(o.timestamp) AS first_seen,
                MAX(o.timestamp) AS last_seen,
                (
                    SELECT o2.run_id
                    FROM fingerprint_occurrences o2
                    JOIN history_scans s
                      ON s.repo = o2.repo
                     AND s.run_id = o2.run_id
                     AND s.attempt = o2.attempt
                    WHERE o2.fingerprint = o.fingerprint
                      AND o2.repo = o.repo
                      AND {join_filter}
                      {"AND datetime(o2.timestamp) >= datetime('now', :since_cutoff)"
                       if since_days is not None else ""}
                    ORDER BY o2.timestamp DESC, o2.run_id DESC
                    LIMIT 1
                ) AS latest_run_id
            FROM fingerprint_occurrences o
            JOIN history_scans s
              ON s.repo = o.repo AND s.run_id = o.run_id AND s.attempt = o.attempt
            LEFT JOIN fingerprints f ON f.fingerprint = o.fingerprint
            WHERE {occurrence_filter}
            GROUP BY o.fingerprint
            ORDER BY occurrence_count DESC, last_seen DESC, o.fingerprint ASC
            """,
            params,
        ).fetchall()

    complete_scans = int(scan_row[0]) if scan_row is not None else 0
    coverage = PatternCoverage(
        complete_scans=complete_scans,
        scan_time_start=_scan_timestamp_to_iso_z(scan_row[1] if scan_row else None),
        scan_time_end=_scan_timestamp_to_iso_z(scan_row[2] if scan_row else None),
        occurrence_time_start=occurrence_row[0] if occurrence_row else None,
        occurrence_time_end=occurrence_row[1] if occurrence_row else None,
    )
    patterns = [
        PatternAggregate(
            fingerprint=str(fingerprint),
            error_type=str(error_type),
            normalized_message=str(normalized_message),
            occurrence_count=int(occurrence_count),
            run_count=int(run_count),
            first_seen=str(first_seen),
            last_seen=str(last_seen),
            latest_run_id=int(latest_run_id) if latest_run_id is not None else 0,
        )
        for (
            fingerprint,
            error_type,
            normalized_message,
            occurrence_count,
            run_count,
            first_seen,
            last_seen,
            latest_run_id,
        ) in rows
    ]
    message = _empty_pattern_message(
        repo, coverage, workflow_file, since, bool(patterns)
    )
    return PatternReport(
        repo=repo,
        workflow=workflow_file,
        since=since,
        coverage=coverage,
        patterns=patterns,
        message=message,
    )


def _empty_pattern_message(
    repo: str,
    coverage: PatternCoverage,
    workflow_file: str | None,
    since: str | None,
    has_patterns: bool,
) -> str:
    if has_patterns:
        return ""
    scope = f" for workflow {workflow_file}" if workflow_file else ""
    window = f" within the last {since}" if since else ""
    if coverage.complete_scans == 0:
        return (
            f"No complete cached scans found for {repo}{scope}{window}. "
            "Run 'ci-context gh run <run-id>' or 'ci-context gh patterns --scan' "
            "to populate the cache first."
        )
    return (
        f"{coverage.complete_scans} complete cached scan(s) exist{scope}{window}, "
        "but no extracted errors match this scope. This is not proof that no "
        "failures occurred; run 'ci-context gh patterns --scan' or "
        "'ci-context gh run <run-id>' to refresh the data."
    )


# ---------------------------------------------------------------------------
# Stats dataclass — typed view of what `stats()` returns
# ---------------------------------------------------------------------------


@dataclass
class CacheStats:
    """Snapshot of cache size and contents, returned by :func:`stats`."""

    fingerprint_count: int
    occurrence_count: int
    scan_count: int
    run_metadata_count: int
    db_size_bytes: int
    db_path: str


# ---------------------------------------------------------------------------
# Path resolution
# ---------------------------------------------------------------------------


def cache_path() -> Path:
    """Return the canonical path to the cache database.

    Platform convention mirrors the *cache* (not *config*) standard for each
    OS so a `pip cache purge` style command in the future would not surprise
    the user:

    * POSIX: ``$XDG_CACHE_HOME/ci-context/history.db`` or
      ``~/.cache/ci-context/history.db``
    * Windows: ``%LOCALAPPDATA%\\ci-context\\history.db`` (falling back to
      ``%APPDATA%`` if LOCALAPPDATA is unset — e.g. in some CI containers)

    Tests can override either variable via ``monkeypatch.setenv``.
    """
    if os.name == "nt":
        # LOCALAPPDATA is the standard Windows cache location.  Fall back to
        # APPDATA (roaming) so a stripped-down environment without
        # LOCALAPPDATA still gets a writable path.
        base_str = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        base = Path.home() / "AppData" / "Local" if not base_str else Path(base_str)
        return base / "ci-context" / "history.db"
    # POSIX
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg) if xdg else Path.home() / ".cache"
    return base / "ci-context" / "history.db"


# ---------------------------------------------------------------------------
# Connection management
# ---------------------------------------------------------------------------


def init_db(conn: sqlite3.Connection) -> None:
    """Create the four cache tables, rebuilding an older cache if needed.

    Idempotent: a database already at ``CACHE_SCHEMA_VERSION`` only runs the
    ``IF NOT EXISTS`` statements.  A cache from an older version is dropped:
    it is disposable TTL data, and rebuilding is safer than a half-migrated
    schema that later code cannot query correctly.
    """
    version_row = conn.execute("PRAGMA user_version").fetchone()
    version = int(version_row[0]) if version_row is not None else 0
    if version != CACHE_SCHEMA_VERSION:
        # Keep the order deterministic and drop everything this module owns.
        conn.executescript(
            """
            DROP TABLE IF EXISTS fingerprint_occurrences;
            DROP TABLE IF EXISTS fingerprints;
            DROP TABLE IF EXISTS history_scans;
            DROP TABLE IF EXISTS run_metadata;
            """
        )

    conn.executescript(
        f"""
        CREATE TABLE IF NOT EXISTS fingerprints (
            fingerprint         TEXT PRIMARY KEY,
            error_type          TEXT NOT NULL,
            normalized_message  TEXT NOT NULL,
            first_seen_at       TEXT NOT NULL,
            last_seen_at        TEXT NOT NULL,
            created_at          TEXT NOT NULL DEFAULT ({_SQLITE_NOW})
        );

        CREATE TABLE IF NOT EXISTS fingerprint_occurrences (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            fingerprint     TEXT NOT NULL,
            run_id          INTEGER NOT NULL,
            attempt         INTEGER NOT NULL,
            repo            TEXT NOT NULL,
            commit_message  TEXT NOT NULL,
            timestamp       TEXT NOT NULL,
            created_at      TEXT NOT NULL DEFAULT ({_SQLITE_NOW}),
            -- One row per (run, attempt, fingerprint, repo): a rerun must not
            -- reuse another attempt's errors, and re-observing the same error
            -- inside one attempt must not inflate occurrence_count.
            UNIQUE(fingerprint, run_id, attempt, repo)
        );
        CREATE INDEX IF NOT EXISTS idx_occurrences_fp
            ON fingerprint_occurrences(fingerprint);
        CREATE INDEX IF NOT EXISTS idx_occurrences_repo_run
            ON fingerprint_occurrences(repo, run_id, attempt);

        CREATE TABLE IF NOT EXISTS history_scans (
            repo            TEXT NOT NULL,
            run_id          INTEGER NOT NULL,
            attempt         INTEGER NOT NULL,
            workflow_file   TEXT NOT NULL DEFAULT '',
            status          TEXT NOT NULL DEFAULT 'complete'
                            CHECK (status IN ('complete', 'partial', 'failed')),
            scanned_at      TEXT NOT NULL DEFAULT ({_SQLITE_NOW}),
            failed_job_ids  TEXT NOT NULL DEFAULT '[]',
            error_count     INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (repo, run_id, attempt)
        );
        CREATE INDEX IF NOT EXISTS idx_scans_repo_scanned
            ON history_scans(repo, scanned_at);

        CREATE TABLE IF NOT EXISTS run_metadata (
            run_id      INTEGER NOT NULL,
            repo        TEXT NOT NULL,
            attempt     INTEGER NOT NULL DEFAULT 1,
            data_json   TEXT NOT NULL,
            created_at  TEXT NOT NULL DEFAULT ({_SQLITE_NOW}),
            PRIMARY KEY (run_id, repo, attempt)
        );
        """
    )
    conn.execute(f"PRAGMA user_version = {CACHE_SCHEMA_VERSION}")
    conn.commit()


@contextlib.contextmanager
def get_connection() -> Iterator[sqlite3.Connection]:
    """Open (or create) the cache DB and run :func:`init_db` on it.

    Returns a context manager that yields a connection and *closes* it on
    exit.  Returning a generator-based manager (rather than the raw
    connection) is deliberate: ``sqlite3.Connection.__exit__`` only
    commits or rolls back the current transaction, it does not close the
    connection — leaving the caller responsible would let file handles
    leak (notably on Windows, where a held handle blocks tempdir cleanup
    and the cache file itself from being replaced on a future call).

    Behaviour on a corrupted cache file: log a warning, delete the file, and
    open a fresh database.  The CLI must never crash because the cache went
    bad — the cache is a performance optimisation, not a source of truth.

    Recommended pattern::

        with get_connection() as conn, conn:
            conn.execute(...)

    The inner ``with conn:`` provides transactional semantics (commit on
    success, rollback on exception); the outer ``with`` then closes the
    connection regardless of outcome.
    """
    path = cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = _open_or_recover(path)
    try:
        yield conn
    finally:
        conn.close()


def _open_or_recover(path: Path) -> sqlite3.Connection:
    """Open the cache DB at ``path``; recreate it on corruption.

    Split out from :func:`get_connection` so the context-manager body stays
    linear and the recovery branch is testable in isolation.
    """
    if path.exists():
        try:
            conn = sqlite3.connect(str(path))
            init_db(conn)
            return conn
        except sqlite3.DatabaseError as exc:
            # File exists but is not a valid SQLite database.  Close, delete,
            # and start over — the cache is best-effort by design.
            logger.warning("Cache DB at %s is corrupted (%s); recreating", path, exc)
            with contextlib.suppress(sqlite3.Error):
                conn.close()
            try:
                path.unlink()
            except OSError as unlink_exc:
                logger.warning("Could not delete corrupted cache %s: %s", path, unlink_exc)

    conn = sqlite3.connect(str(path))
    init_db(conn)
    return conn


# ---------------------------------------------------------------------------
# Fingerprint storage
# ---------------------------------------------------------------------------


def store_fingerprints(
    run_id: int,
    repo: str,
    commit_message: str,
    timestamp: str,
    entries: Mapping[str, tuple[str, str]],
    *,
    attempt: int = 1,
    workflow_file: str = "",
    complete: bool = True,
    failed_job_ids: Sequence[int] = (),
) -> None:
    """Record a whole run attempt's scan result as ONE transaction.

    Args:
        run_id: GitHub Actions run id where the errors were observed.
        repo: ``owner/repo`` string scoping the occurrences.
        commit_message: commit message of the run, for matcher commit-pattern hints.
        timestamp: ISO-8601 ``Z`` string for when the run happened.
        entries: ``fingerprint -> (error_type, normalized_message)`` mapping,
            e.g. ``{fp: (e.error_type, normalize_error_message(e))}``.
        attempt: Workflow attempt number the entries belong to.
        workflow_file: Workflow filename used to scope this history scan.
        complete: True only when every failed job log was read successfully.
            Incomplete scans are recorded for diagnostics but never written as
            errors and never count as a cache hit.
        failed_job_ids: Job ids whose logs could not be fetched.

    A complete scan replaces all previous occurrences for the same attempt,
    so reruns and extractor changes cannot leave stale rows behind.  The scan
    row and its occurrences share one transaction: either both are written or
    neither is.
    """
    status = "complete" if complete else "partial"
    with get_connection() as conn, conn:
        if complete:
            conn.execute(
                "DELETE FROM fingerprint_occurrences WHERE repo = ? AND run_id = ? "
                "AND attempt = ?",
                (repo, run_id, attempt),
            )
            for fingerprint, (error_type, normalized_message) in entries.items():
                _upsert_fingerprint_occurrence(
                    conn,
                    fingerprint,
                    error_type,
                    normalized_message,
                    run_id,
                    repo,
                    commit_message,
                    timestamp,
                    attempt=attempt,
                )

        conn.execute(
            """
            INSERT INTO history_scans (
                repo, run_id, attempt, workflow_file, status,
                scanned_at, failed_job_ids, error_count
            ) VALUES (?, ?, ?, ?, ?, datetime('now'), ?, ?)
            ON CONFLICT(repo, run_id, attempt) DO UPDATE SET
                workflow_file = excluded.workflow_file,
                status = excluded.status,
                scanned_at = excluded.scanned_at,
                failed_job_ids = excluded.failed_job_ids,
                error_count = excluded.error_count
            """,
            (
                repo,
                run_id,
                attempt,
                workflow_file,
                status,
                json.dumps(list(failed_job_ids)),
                len(entries),
            ),
        )


def store_fingerprint(
    fingerprint: str,
    error_type: str,
    normalized_message: str,
    run_id: int,
    repo: str,
    commit_message: str,
    timestamp: str,
    *,
    attempt: int = 1,
) -> None:
    """Add one fingerprint occurrence without replacing the attempt's others.

    This is a low-level/additive helper for seeding a single row. It does not
    create or advance a history scan record, so use :func:`store_fingerprints`
    to record a complete (or partial) attempt result. A row written here only
    becomes visible once a fresh complete scan exists for the same attempt.
    """
    with get_connection() as conn, conn:
        _upsert_fingerprint_occurrence(
            conn,
            fingerprint,
            error_type,
            normalized_message,
            run_id,
            repo,
            commit_message,
            timestamp,
            attempt=attempt,
        )


def _upsert_fingerprint_occurrence(
    conn: sqlite3.Connection,
    fingerprint: str,
    error_type: str,
    normalized_message: str,
    run_id: int,
    repo: str,
    commit_message: str,
    timestamp: str,
    *,
    attempt: int = 1,
) -> None:
    """UPSERT one (fingerprint, occurrence) pair on an open connection.

    The ``fingerprints`` UPSERT keeps the most recent ``last_seen_at`` and
    re-anchors the TTL on every observation; the UNIQUE constraint on
    (fingerprint, run_id, attempt, repo) is refreshed rather than ignored.

    Takes the connection (rather than opening one) so callers control the
    transaction boundary — :func:`store_fingerprints` writes a whole run
    atomically, while :func:`store_fingerprint` wraps a single pair.
    """
    conn.execute(
        """
        INSERT INTO fingerprints (
            fingerprint, error_type, normalized_message,
            first_seen_at, last_seen_at
        ) VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(fingerprint) DO UPDATE SET
            error_type = excluded.error_type,
            normalized_message = excluded.normalized_message,
            last_seen_at = excluded.last_seen_at,
            created_at = excluded.created_at
        """,
        (fingerprint, error_type, normalized_message, timestamp, timestamp),
    )
    conn.execute(
        """
        INSERT INTO fingerprint_occurrences (
            fingerprint, run_id, attempt, repo, commit_message, timestamp
        ) VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(fingerprint, run_id, attempt, repo) DO UPDATE SET
            commit_message = excluded.commit_message,
            timestamp = excluded.timestamp,
            created_at = excluded.created_at
        """,
        (fingerprint, run_id, attempt, repo, commit_message, timestamp),
    )


def get_complete_scan_keys(repo: str) -> set[tuple[int, int]]:
    """Return ``(run_id, attempt)`` pairs with a fresh, complete scan record.

    This is the cache-hit signal for history scanning.  It is deliberately
    separate from occurrence rows: a failed run that produced zero extractable
    errors still has a complete scan and must not be fetched again.
    """
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT run_id, attempt FROM history_scans
            WHERE repo = ? AND status = 'complete'
              AND scanned_at >= datetime('now', ?)
            """,
            (repo, f"-{CACHE_TTL_DAYS} days"),
        ).fetchall()
    return {(int(run_id), int(attempt)) for run_id, attempt in rows}


def get_fingerprint_occurrences(
    repo: str | None = None,
    fingerprints: list[str] | None = None,
) -> dict[str, list[HistoricalOccurrence]]:
    """Return occurrences from fresh, complete history scans.

    Args:
        repo: If set, only occurrences for this ``owner/repo`` are returned.
            Other repos' data is filtered out so the history matcher never
            conflates distinct projects.
        fingerprints: If set, restrict the result to these fingerprints.
            ``None`` means "all fingerprints"; an empty list means "none".

    Returns:
        Mapping of ``fingerprint -> [HistoricalOccurrence]`` ordered oldest
        first.  Fingerprints with no live (non-expired) occurrences are
        omitted, so a fingerprint not in the result is indistinguishable
        from one that has never been seen.
    """
    if fingerprints is not None and not fingerprints:
        return {}
    with get_connection() as conn:
        # Build the WHERE clause incrementally so unused filters don't add
        # a NULL-check overhead.  `?1` / `?2` placeholders reference the
        # optional positional binds below.
        clauses = [
            "s.status = 'complete'",
            "s.scanned_at >= datetime('now', ?1)",
        ]
        params: list[object] = [f"-{CACHE_TTL_DAYS} days"]

        if repo is not None:
            clauses.append("o.repo = ?2")
            params.append(repo)
            fp_placeholder_start = 3
        else:
            fp_placeholder_start = 2

        if fingerprints is not None:
            placeholders = ",".join(
                f"?{fp_placeholder_start + i}" for i in range(len(fingerprints))
            )
            clauses.append(f"o.fingerprint IN ({placeholders})")
            params.extend(fingerprints)

        sql = f"""
            SELECT o.fingerprint, o.run_id, o.attempt, o.commit_message, o.timestamp,
                   f.error_type, f.normalized_message
            FROM fingerprint_occurrences o
            JOIN history_scans s
              ON s.repo = o.repo AND s.run_id = o.run_id AND s.attempt = o.attempt
            LEFT JOIN fingerprints f ON f.fingerprint = o.fingerprint
            WHERE {' AND '.join(clauses)}
            ORDER BY o.timestamp ASC
        """
        rows = conn.execute(sql, params).fetchall()

    result: dict[str, list[HistoricalOccurrence]] = {}
    for fp, run_id, attempt, commit_message, timestamp, error_type, normalized_message in rows:
        result.setdefault(fp, []).append(
            HistoricalOccurrence(
                run_id=run_id,
                timestamp=timestamp,
                commit_message=commit_message,
                error_type=error_type or "",
                normalized_message=normalized_message or "",
                attempt=attempt,
            )
        )
    return result


# ---------------------------------------------------------------------------
# Run metadata storage
# ---------------------------------------------------------------------------


def _serialize_run(run: WorkflowRunInfo) -> str:
    """Serialise a WorkflowRunInfo to a JSON string for run_metadata.data_json.

    WorkflowRunInfo carries a ``datetime`` which ``json.dumps`` cannot
    serialise by default.  ISO-format it explicitly so a future
    ``json.loads`` round-trip yields an equivalent value.
    """
    payload = asdict(run)
    payload["created_at"] = run.created_at.isoformat()
    return json.dumps(payload)


def _deserialize_run(data_json: str) -> WorkflowRunInfo:
    """Inverse of :func:`_serialize_run`; parses ``created_at`` back to datetime."""
    payload = json.loads(data_json)
    payload["created_at"] = datetime.fromisoformat(payload["created_at"])
    return WorkflowRunInfo(**payload)


def store_run_metadata(
    run_id: int,
    repo: str,
    run: WorkflowRunInfo,
    *,
    attempt: int | None = None,
) -> None:
    """Cache a ``WorkflowRunInfo`` keyed by ``(run_id, repo, attempt)``.

    UPSERT semantics: re-caching the same run refreshes both the payload
    and the TTL anchor.  Note that the stored object is a *snapshot* — if
    the run later changes state on GitHub, the cache will not know until
    the caller overwrites it.
    """
    key_attempt = run.attempt if attempt is None else attempt
    with get_connection() as conn, conn:
        conn.execute(
            """
            INSERT INTO run_metadata (run_id, repo, attempt, data_json)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(run_id, repo, attempt) DO UPDATE SET
                data_json = excluded.data_json,
                created_at = excluded.created_at
            """,
            (run_id, repo, key_attempt, _serialize_run(run)),
        )


def get_run_metadata(
    run_id: int,
    repo: str,
    *,
    attempt: int | None = None,
) -> WorkflowRunInfo | None:
    """Return a cached ``WorkflowRunInfo`` or ``None`` if missing / expired.

    With ``attempt=None`` the highest cached attempt is returned, matching
    the "latest attempt" read path without mixing attempts with each other.
    ``None`` is intentionally indistinguishable from "expired" so callers
    cannot accidentally surface stale data by treating a miss as success.
    """
    with get_connection() as conn:
        if attempt is None:
            row = conn.execute(
                """
                SELECT data_json FROM run_metadata
                WHERE run_id = ? AND repo = ?
                  AND created_at >= datetime('now', ?)
                ORDER BY attempt DESC
                LIMIT 1
                """,
                (run_id, repo, f"-{CACHE_TTL_DAYS} days"),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT data_json FROM run_metadata
                WHERE run_id = ? AND repo = ? AND attempt = ?
                  AND created_at >= datetime('now', ?)
                """,
                (run_id, repo, attempt, f"-{CACHE_TTL_DAYS} days"),
            ).fetchone()
    if row is None:
        return None
    return _deserialize_run(row[0])


# ---------------------------------------------------------------------------
# Maintenance
# ---------------------------------------------------------------------------


def clear() -> int:
    """Delete every row from every table.  Returns the number removed.

    Idempotent: calling on an already-empty cache returns 0.  The DB file
    itself is left in place (with the schema) so the next read does not
    have to run :func:`init_db` from scratch.
    """
    with get_connection() as conn, conn:
        total = 0
        for table in (
            "fingerprint_occurrences",
            "history_scans",
            "fingerprints",
            "run_metadata",
        ):
            cur = conn.execute(f"DELETE FROM {table}")
            total += cur.rowcount
    return total


def purge_expired() -> int:
    """Delete expired cache data.  Returns the number of removed rows.

    History occurrences are kept only while their scan record is a fresh,
    complete scan.  Expired or partial scans and their occurrences are deleted
    together; fingerprint metadata and run metadata keep their own TTL.
    The CLI does not invoke this automatically.
    """
    with get_connection() as conn, conn:
        total = 0
        cutoff = f"-{CACHE_TTL_DAYS} days"
        cur = conn.execute(
            """
            DELETE FROM fingerprint_occurrences
            WHERE NOT EXISTS (
                SELECT 1 FROM history_scans s
                WHERE s.repo = fingerprint_occurrences.repo
                  AND s.run_id = fingerprint_occurrences.run_id
                  AND s.attempt = fingerprint_occurrences.attempt
                  AND s.status = 'complete'
                  AND s.scanned_at >= datetime('now', ?)
            )
            """,
            (cutoff,),
        )
        total += cur.rowcount
        cur = conn.execute(
            "DELETE FROM history_scans WHERE scanned_at < datetime('now', ?)",
            (cutoff,),
        )
        total += cur.rowcount
        for table in ("fingerprints", "run_metadata"):
            cur = conn.execute(
                f"DELETE FROM {table} WHERE created_at < datetime('now', ?)",
                (cutoff,),
            )
            total += cur.rowcount
    return total


def stats() -> CacheStats:
    """Return a snapshot of cache contents and on-disk size.

    Used by the ``ci-context cache stats`` command and as a
    quick smoke test that the DB is reachable.  ``db_size_bytes`` is the
    raw file size — SQLite may report slightly different "used" sizes
    internally after a VACUUM, but the on-disk number is what the user
    cares about.
    """
    with get_connection() as conn:
        fingerprint_count = conn.execute("SELECT COUNT(*) FROM fingerprints").fetchone()[0]
        occurrence_count = conn.execute(
            "SELECT COUNT(*) FROM fingerprint_occurrences"
        ).fetchone()[0]
        scan_count = conn.execute("SELECT COUNT(*) FROM history_scans").fetchone()[0]
        run_metadata_count = conn.execute("SELECT COUNT(*) FROM run_metadata").fetchone()[0]

    path = cache_path()
    try:
        db_size_bytes = path.stat().st_size
    except OSError:
        # Cache file might not exist yet on a brand-new install — treat as 0
        # rather than failing the stats command.
        db_size_bytes = 0

    return CacheStats(
        fingerprint_count=fingerprint_count,
        occurrence_count=occurrence_count,
        scan_count=int(scan_count),
        run_metadata_count=run_metadata_count,
        db_size_bytes=db_size_bytes,
        db_path=str(path),
    )


# ---------------------------------------------------------------------------
# Helpers exported for tests
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    """Return the current UTC time as an ISO-8601 ``Z`` string.

    The fingerprint occurrence ``timestamp`` column is the *event* time,
    not the cache time; this helper exists so tests and CLI callers can
    produce the same format the matcher expects from a fresh run.
    """
    return datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
