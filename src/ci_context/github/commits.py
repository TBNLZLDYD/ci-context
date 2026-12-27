"""Commit/Diff data fetching — provide the triggering commit's diff summary.

For CI failure diagnosis the most valuable context after the error itself is
*what changed* right before the failure: the commit message tells intent, the
author and changed-file list tell which part of the codebase to suspect. This
module keeps the data layer lossless (full message + full SHA; first-line and
short-SHA truncation are rendering concerns), so downstream matchers and
renderers share one source of truth.
"""

from __future__ import annotations

import logging
from itertools import islice

from github.Commit import Commit as PyGithubCommit

from ci_context.github.client import GitHubClient
from ci_context.models import ChangedFile, CommitInfo, ReportWarning

logger = logging.getLogger(__name__)

# Commits in large repos can touch thousands of files (vendored code, merge
# commits, generated artifacts). A handful is usually enough to spot what broke
# the build, so cap the list to keep the report readable and avoid pulling
# pages of file data we would never display.
MAX_CHANGED_FILES = 50


def get_commit_context(
    client: GitHubClient,
    owner_repo: str,
    sha: str,
    *,
    warnings: list[ReportWarning] | None = None,
) -> CommitInfo:
    """
    Get a commit's context (message, author, changed-file diff summary).

    Args:
        client: GitHubClient instance
        owner_repo: Repository in "owner/repo" format
        sha: Full commit SHA

    Returns:
        CommitInfo dataclass

    A per-resource fetch failure (the requested commit is unknown, rate-limited,
    the network fails, or a later changed-files page cannot be read) degrades
    to a stub CommitInfo and appends a warning when a list was supplied. A
    repository-level failure (client.get_repo) is NOT caught here and
    propagates so auth/not-found errors surface clearly.
    """
    repo = client.get_repo(owner_repo)
    try:
        commit: PyGithubCommit = repo.get_commit(sha)
        # commit.files is a PaginatedList in PyGithub 2.9: only consume the
        # pages needed for MAX_CHANGED_FILES, not the whole list.
        changed_files = [
            ChangedFile(path=f.filename, additions=f.additions, deletions=f.deletions)
            for f in islice(commit.files, MAX_CHANGED_FILES)
        ]
        return CommitInfo(
            sha=commit.sha or sha,
            message=commit.commit.message or "",
            author=commit.commit.author.name or "",
            changed_files=changed_files,
        )
    except Exception as e:
        logger.warning("Could not fetch commit %s in %s: %s", sha, owner_repo, e)
        if warnings is not None:
            warnings.append(
                ReportWarning(
                    source="commit",
                    message=f"Could not fetch commit {sha} in {owner_repo}: {e}",
                )
            )
        return CommitInfo(sha=sha, message="", author="")


def get_commit_message(
    client: GitHubClient,
    owner_repo: str,
    sha: str,
    *,
    warnings: list[ReportWarning] | None = None,
) -> str:
    """
    Return the first line of a commit message (lightweight history metadata).

    Distinct from ``get_commit_context``: history matching only needs the
    subject line to spot commit-message patterns, and the full context fetch
    also pulls the changed-files diff — prohibitively expensive across up to 30
    historical runs. This keeps the per-run cost to a single unadorned commit.

    Returns:
        First line of the commit message, or "" on any failure (never raises).
    """
    try:
        repo = client.get_repo(owner_repo)
        message = repo.get_commit(sha).commit.message or ""
    except Exception as e:
        # A missing commit (force-pushed history, deleted branch) must not abort
        # the history scan — an empty message only weakens the pattern hint.
        logger.warning("Could not fetch commit message for %s in %s: %s", sha, owner_repo, e)
        if warnings is not None:
            warnings.append(
                ReportWarning(
                    source="history",
                    message=(
                        f"Could not fetch the commit message for {sha} in "
                        f"{owner_repo}: {e}"
                    ),
                )
            )
        return ""
    first_line = message.splitlines()[0] if message.splitlines() else ""
    return first_line
