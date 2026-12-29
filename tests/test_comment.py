"""Tests for PR report comment upsert and --comment CLI handling."""

import json
import unittest
from contextlib import ExitStack
from datetime import datetime
from unittest.mock import MagicMock, patch

import httpx
import typer

from ci_context.cli.gh import _publish_comment, run_command
from ci_context.github.prs import (
    COMMENT_MARKER_TEMPLATE,
    build_comment_body,
    upsert_pr_comment,
)
from ci_context.models import FailureReport, PRInfo, ReportWarning, WorkflowRunInfo

_TOKEN = "ghp_SUPERSECRET_TOKEN"


def _response(
    status_code: int,
    *,
    method: str = "GET",
    json: object | None = None,
    content: bytes | None = None,
) -> httpx.Response:
    """Build an httpx.Response with a request attached so raise_for_status works."""
    request = httpx.Request(
        method, "https://api.github.com/repos/owner/repo/issues/7/comments"
    )
    if content is not None:
        return httpx.Response(status_code, content=content, request=request)
    return httpx.Response(status_code, json=json, request=request)


def _make_client(
    *,
    get_pages: object = None,
    get_error: Exception | None = None,
    post_response: httpx.Response | None = None,
    post_error: Exception | None = None,
    patch_response: httpx.Response | None = None,
    patch_error: Exception | None = None,
) -> MagicMock:
    """Build a GitHubClient stand-in with configurable GET/POST/PATCH behavior."""
    client = MagicMock()
    client.token = _TOKEN
    if get_error is not None:
        client.get.side_effect = get_error
    elif isinstance(get_pages, list):
        client.get.side_effect = get_pages
    else:
        client.get.return_value = get_pages if get_pages is not None else _response(
            200, json=[]
        )
    if post_error is not None:
        client.httpx_client.post.side_effect = post_error
    elif post_response is not None:
        client.httpx_client.post.return_value = post_response
    if patch_error is not None:
        client.httpx_client.patch.side_effect = patch_error
    elif patch_response is not None:
        client.httpx_client.patch.return_value = patch_response
    return client


def _make_run_info() -> WorkflowRunInfo:
    return WorkflowRunInfo(
        id=12345,
        status="completed",
        conclusion="failure",
        workflow_name="CI",
        head_sha="abc1234",
        event="push",
        created_at=datetime(2026, 1, 1),
        url="https://github.com/owner/repo/actions/runs/12345",
        attempt=1,
        duration_seconds=60.0,
    )


def _make_pr(number: int = 7) -> PRInfo:
    return PRInfo(
        number=number,
        title="Fix build",
        author="bob",
        status="open",
        review_state="approved",
    )


def _make_report(*, pr: PRInfo | None = None) -> FailureReport:
    return FailureReport(run=_make_run_info(), pr=pr)


def _make_mock_ctx() -> MagicMock:
    ctx = MagicMock()
    ctx.obj = {"verbose": False}
    return ctx


def _invoke_run_command(
    report: FailureReport,
    *,
    json_output: bool = False,
    markdown_output: bool = False,
    comment: bool = False,
    find_pr_kwargs: dict[str, object] | None = None,
    upsert_kwargs: dict[str, object] | None = None,
) -> tuple[MagicMock, MagicMock, int | None]:
    """Invoke run_command for a failed run with the heavy dependencies patched."""
    mock_console = MagicMock()
    mock_client = MagicMock()
    mock_client.__enter__.return_value = mock_client
    mock_client.__exit__.return_value = False
    mock_echo = MagicMock()
    patches = [
        patch("ci_context.cli.gh.resolve_token", return_value="fake-token"),
        patch("ci_context.cli.gh.resolve_repo", return_value="owner/repo"),
        patch("ci_context.cli.gh.GitHubClient", return_value=mock_client),
        patch("ci_context.cli.gh.get_run", return_value=report.run),
        patch("ci_context.cli.gh.assemble_failure_report", return_value=report),
        patch("ci_context.cli.gh._apply_config_patterns"),
        patch("ci_context.cli.gh.typer.echo", mock_echo),
        patch("ci_context.cli.gh.console", mock_console),
    ]
    if find_pr_kwargs is not None:
        patches.append(patch("ci_context.cli.gh.find_pr_number", **find_pr_kwargs))
    if upsert_kwargs is not None:
        patches.append(patch("ci_context.cli.gh.upsert_pr_comment", **upsert_kwargs))
    exit_code: int | None = None
    with ExitStack() as stack:
        for entered in patches:
            stack.enter_context(entered)
        try:
            run_command(
                ctx=_make_mock_ctx(),
                run_id=12345,
                repo=None,
                attempt=None,
                force=False,
                no_history=False,
                no_pr=False,
                max_history=30,
                error_lines=5,
                json_output=json_output,
                markdown_output=markdown_output,
                comment=comment,
                no_color=False,
                token=None,
            )
        except typer.Exit as exc:
            exit_code = exc.exit_code
    return mock_console, mock_echo, exit_code


class TestCommentMarker(unittest.TestCase):
    """Verify the hidden per-run marker and comment body construction."""

    def test_build_comment_body_marker_is_hidden_and_scoped_to_run(self):
        markdown = "# CI Failure Report\n\nbody"
        body = build_comment_body(markdown, 12345)
        self.assertEqual(
            COMMENT_MARKER_TEMPLATE.format(run_id=12345),
            "<!-- ci-context:report:12345 -->",
        )
        first_line, separator, remainder = body.partition("\n")
        self.assertEqual(first_line, "<!-- ci-context:report:12345 -->")
        self.assertEqual(separator, "\n")
        self.assertEqual(remainder, markdown)
        self.assertTrue(first_line.startswith("<!--"))
        self.assertTrue(first_line.endswith("-->"))
        self.assertIn("12345", first_line)

    def test_markers_for_different_runs_do_not_overlap(self):
        marker = COMMENT_MARKER_TEMPLATE.format(run_id=123)
        self.assertNotIn(marker, COMMENT_MARKER_TEMPLATE.format(run_id=1234))
        self.assertNotIn(marker, COMMENT_MARKER_TEMPLATE.format(run_id=9123))


class TestUpsertPrCommentSuccess(unittest.TestCase):
    """Verify create/update routing, URLs, bodies, and pagination boundaries."""

    def test_first_comment_creates_with_post(self):
        client = _make_client(
            get_pages=_response(
                200, json=[{"id": 5, "body": "existing unrelated comment"}]
            ),
            post_response=_response(201, method="POST", json={"id": 11}),
        )
        warnings: list[ReportWarning] = []
        result = upsert_pr_comment(
            client, "owner/repo", 7, 12345, "# report", warnings=warnings
        )
        self.assertEqual(result, "created")
        body = build_comment_body("# report", 12345)
        client.get.assert_called_once_with(
            "/repos/owner/repo/issues/7/comments?per_page=100&page=1"
        )
        client.httpx_client.post.assert_called_once_with(
            "/repos/owner/repo/issues/7/comments", json={"body": body}
        )
        client.httpx_client.patch.assert_not_called()
        self.assertEqual(warnings, [])

    def test_existing_marker_updates_with_patch(self):
        old_body = build_comment_body("# old report", 12345)
        client = _make_client(
            get_pages=_response(
                200,
                json=[
                    {"id": 99, "body": old_body},
                    {"id": 100, "body": "someone else's comment"},
                ],
            ),
            patch_response=_response(200, method="PATCH", json={"id": 99}),
        )
        warnings: list[ReportWarning] = []
        result = upsert_pr_comment(
            client, "owner/repo", 7, 12345, "# new report", warnings=warnings
        )
        self.assertEqual(result, "updated")
        body = build_comment_body("# new report", 12345)
        client.httpx_client.patch.assert_called_once_with(
            "/repos/owner/repo/issues/comments/99", json={"body": body}
        )
        client.httpx_client.post.assert_not_called()
        self.assertEqual(warnings, [])

    def test_other_runs_comment_is_not_updated(self):
        other_run_body = build_comment_body("# another run", 67890)
        client = _make_client(
            get_pages=_response(200, json=[{"id": 99, "body": other_run_body}]),
            post_response=_response(201, method="POST", json={"id": 101}),
        )
        result = upsert_pr_comment(
            client, "owner/repo", 7, 12345, "# report", warnings=[]
        )
        self.assertEqual(result, "created")
        client.httpx_client.post.assert_called_once()
        client.httpx_client.patch.assert_not_called()

    def test_marker_on_second_page_is_found_and_updated(self):
        page_one = [{"id": i, "body": f"filler {i}"} for i in range(100)]
        page_two = [{"id": 555, "body": build_comment_body("# old", 12345)}]
        client = _make_client(
            get_pages=[
                _response(200, json=page_one),
                _response(200, json=page_two),
            ],
            patch_response=_response(200, method="PATCH", json={"id": 555}),
        )
        result = upsert_pr_comment(
            client, "owner/repo", 7, 12345, "# report", warnings=[]
        )
        self.assertEqual(result, "updated")
        urls = [call.args[0] for call in client.get.call_args_list]
        self.assertEqual(
            urls,
            [
                "/repos/owner/repo/issues/7/comments?per_page=100&page=1",
                "/repos/owner/repo/issues/7/comments?per_page=100&page=2",
            ],
        )
        client.httpx_client.patch.assert_called_once_with(
            "/repos/owner/repo/issues/comments/555",
            json={"body": build_comment_body("# report", 12345)},
        )
        client.httpx_client.post.assert_not_called()

    def test_short_page_stops_pagination(self):
        client = _make_client(
            get_pages=_response(200, json=[{"id": 1, "body": "filler"}]),
            post_response=_response(201, method="POST", json={"id": 2}),
        )
        result = upsert_pr_comment(
            client, "owner/repo", 7, 12345, "# report", warnings=[]
        )
        self.assertEqual(result, "created")
        self.assertEqual(client.get.call_count, 1)

    def test_pagination_stops_after_ten_pages(self):
        full_page = [{"id": i, "body": f"filler {i}"} for i in range(100)]
        client = _make_client(
            get_pages=_response(200, json=full_page),
            post_response=_response(201, method="POST", json={"id": 2}),
        )
        result = upsert_pr_comment(
            client, "owner/repo", 7, 12345, "# report", warnings=[]
        )
        self.assertEqual(result, "created")
        self.assertEqual(client.get.call_count, 10)
        self.assertTrue(
            client.get.call_args_list[-1].args[0].endswith("per_page=100&page=10")
        )


class TestUpsertPrCommentFailures(unittest.TestCase):
    """Verify every failure degrades to a warning and never raises."""

    def test_post_403_appends_warning_and_returns_none(self):
        client = _make_client(
            get_pages=_response(200, json=[]),
            post_response=_response(
                403, method="POST", json={"message": "Resource not accessible"}
            ),
        )
        warnings = [ReportWarning(source="existing", message="keep me")]
        result = upsert_pr_comment(
            client, "owner/repo", 7, 12345, "# report", warnings=warnings
        )
        self.assertIsNone(result)
        self.assertEqual(len(warnings), 2)
        self.assertEqual(warnings[0], ReportWarning(source="existing", message="keep me"))
        warning = warnings[1]
        self.assertEqual(warning.source, "comment")
        self.assertIn("Could not publish PR comment for run 12345", warning.message)
        self.assertIn("403", warning.message)
        self.assertIn("The report was still generated.", warning.message)
        self.assertNotIn(_TOKEN, warning.message)
        client.httpx_client.post.assert_called_once()
        client.httpx_client.patch.assert_not_called()

    def test_patch_403_appends_warning_and_returns_none(self):
        client = _make_client(
            get_pages=_response(
                200, json=[{"id": 99, "body": build_comment_body("# old", 12345)}]
            ),
            patch_response=_response(
                403, method="PATCH", json={"message": "Resource not accessible"}
            ),
        )
        warnings: list[ReportWarning] = []
        result = upsert_pr_comment(
            client, "owner/repo", 7, 12345, "# report", warnings=warnings
        )
        self.assertIsNone(result)
        self.assertEqual([w.source for w in warnings], ["comment"])
        self.assertIn("403", warnings[0].message)
        client.httpx_client.patch.assert_called_once()
        client.httpx_client.post.assert_not_called()

    def test_get_403_appends_warning_without_writing(self):
        client = _make_client(
            get_pages=_response(403, json={"message": "Resource not accessible"})
        )
        warnings: list[ReportWarning] = []
        result = upsert_pr_comment(
            client, "owner/repo", 7, 12345, "# report", warnings=warnings
        )
        self.assertIsNone(result)
        self.assertEqual([w.source for w in warnings], ["comment"])
        self.assertIn("403", warnings[0].message)
        client.get.assert_called_once()
        client.httpx_client.post.assert_not_called()
        client.httpx_client.patch.assert_not_called()

    def test_network_error_on_post_appends_warning(self):
        client = _make_client(
            get_pages=_response(200, json=[]),
            post_error=httpx.ConnectError("connection refused"),
        )
        warnings: list[ReportWarning] = []
        result = upsert_pr_comment(
            client, "owner/repo", 7, 12345, "# report", warnings=warnings
        )
        self.assertIsNone(result)
        self.assertEqual([w.source for w in warnings], ["comment"])
        self.assertIn("connection refused", warnings[0].message)
        self.assertNotIn(_TOKEN, warnings[0].message)
        client.httpx_client.post.assert_called_once()
        client.httpx_client.patch.assert_not_called()

    def test_network_error_on_get_appends_warning(self):
        client = _make_client(get_error=httpx.ReadTimeout("timed out"))
        warnings: list[ReportWarning] = []
        result = upsert_pr_comment(
            client, "owner/repo", 7, 12345, "# report", warnings=warnings
        )
        self.assertIsNone(result)
        self.assertEqual([w.source for w in warnings], ["comment"])
        self.assertIn("timed out", warnings[0].message)
        client.httpx_client.post.assert_not_called()
        client.httpx_client.patch.assert_not_called()

    def test_non_list_json_response_appends_warning(self):
        client = _make_client(
            get_pages=_response(200, json={"message": "unexpected object"})
        )
        warnings: list[ReportWarning] = []
        result = upsert_pr_comment(
            client, "owner/repo", 7, 12345, "# report", warnings=warnings
        )
        self.assertIsNone(result)
        self.assertEqual([w.source for w in warnings], ["comment"])
        self.assertIn("not a JSON list", warnings[0].message)
        client.httpx_client.post.assert_not_called()

    def test_invalid_json_response_appends_warning(self):
        client = _make_client(get_pages=_response(200, content=b"not-json"))
        warnings: list[ReportWarning] = []
        result = upsert_pr_comment(
            client, "owner/repo", 7, 12345, "# report", warnings=warnings
        )
        self.assertIsNone(result)
        self.assertEqual([w.source for w in warnings], ["comment"])
        client.httpx_client.post.assert_not_called()

    def test_non_object_comment_entry_appends_warning(self):
        client = _make_client(get_pages=_response(200, json=["not-an-object"]))
        warnings: list[ReportWarning] = []
        result = upsert_pr_comment(
            client, "owner/repo", 7, 12345, "# report", warnings=warnings
        )
        self.assertIsNone(result)
        self.assertEqual([w.source for w in warnings], ["comment"])
        self.assertIn("non-object", warnings[0].message)
        client.httpx_client.post.assert_not_called()

    def test_marker_without_integer_id_appends_warning(self):
        for bad_item in (
            {"body": build_comment_body("# old", 12345)},
            {"id": "not-an-int", "body": build_comment_body("# old", 12345)},
        ):
            with self.subTest(item=bad_item):
                client = _make_client(get_pages=_response(200, json=[bad_item]))
                warnings: list[ReportWarning] = []
                result = upsert_pr_comment(
                    client, "owner/repo", 7, 12345, "# report", warnings=warnings
                )
                self.assertIsNone(result)
                self.assertEqual([w.source for w in warnings], ["comment"])
                self.assertIn("no integer id", warnings[0].message)
                client.httpx_client.post.assert_not_called()
                client.httpx_client.patch.assert_not_called()

    def test_failure_without_warnings_list_does_not_raise(self):
        client = _make_client(
            get_pages=_response(200, json=[]),
            post_response=_response(403, method="POST", json={"message": "nope"}),
        )
        self.assertIsNone(upsert_pr_comment(client, "owner/repo", 7, 12345, "# report"))

    def test_malformed_owner_repo_appends_warning(self):
        for bad_repo in ("owner-only", "/repo"):
            with self.subTest(repo=bad_repo):
                client = _make_client()
                warnings: list[ReportWarning] = []
                result = upsert_pr_comment(
                    client, bad_repo, 7, 12345, "# report", warnings=warnings
                )
                self.assertIsNone(result)
                self.assertEqual([w.source for w in warnings], ["comment"])
                self.assertIn("Could not publish PR comment for run 12345", warnings[0].message)
                client.get.assert_not_called()
                client.httpx_client.post.assert_not_called()
                client.httpx_client.patch.assert_not_called()


class TestCommentCli(unittest.TestCase):
    """Verify --comment keeps stdout independent and failures non-fatal."""

    def test_publish_comment_without_pr_warns_and_skips_upsert(self):
        report = _make_report(pr=None)
        client = MagicMock()
        with (
            patch("ci_context.cli.gh.find_pr_number", return_value=None) as find_pr,
            patch("ci_context.cli.gh.upsert_pr_comment") as upsert,
            patch("ci_context.cli.gh.console"),
        ):
            _publish_comment(client, "owner/repo", report)
        find_pr.assert_called_once()
        find_args, find_kwargs = find_pr.call_args
        self.assertEqual(find_args[1:], ("owner/repo", 12345))
        self.assertIs(find_args[0], client)
        self.assertIs(find_kwargs["warnings"], report.warnings)
        upsert.assert_not_called()
        self.assertEqual(len(report.warnings), 1)
        warning = report.warnings[0]
        self.assertEqual(warning.source, "comment")
        self.assertIn("No pull request is associated with run 12345", warning.message)
        self.assertIn("skipped --comment", warning.message)

    def test_publish_comment_uses_report_pr_and_markdown(self):
        report = _make_report(pr=_make_pr(7))
        client = MagicMock()
        with (
            patch("ci_context.cli.gh.find_pr_number") as find_pr,
            patch("ci_context.cli.gh.upsert_pr_comment", return_value="created") as upsert,
            patch("ci_context.cli.gh.console") as console,
        ):
            _publish_comment(client, "owner/repo", report)
        find_pr.assert_not_called()
        upsert.assert_called_once()
        args, kwargs = upsert.call_args
        self.assertIs(args[0], client)
        self.assertEqual(args[1], "owner/repo")
        self.assertEqual(args[2], 7)
        self.assertEqual(args[3], 12345)
        markdown = args[4]
        self.assertTrue(markdown.startswith("# CI Failure Report"))
        self.assertIn("## Run Overview", markdown)
        self.assertIn("## Quick Actions", markdown)
        self.assertIs(kwargs["warnings"], report.warnings)
        self.assertIn("PR comment created on PR #7", str(console.print.call_args_list))

    def test_json_stdout_still_posts_markdown_comment(self):
        report = _make_report(pr=_make_pr(7))
        captured: dict[str, object] = {}

        def fake_upsert(client, repo, pr_number, run_id, markdown_report, *, warnings=None):
            captured.update(
                repo=repo,
                pr_number=pr_number,
                run_id=run_id,
                markdown=markdown_report,
                warnings=warnings,
            )
            return "created"

        _console, echo, exit_code = _invoke_run_command(
            report,
            json_output=True,
            comment=True,
            upsert_kwargs={"side_effect": fake_upsert},
        )
        self.assertIsNone(exit_code)
        echo.assert_called_once()
        payload = json.loads(echo.call_args.args[0])
        self.assertEqual(payload["run"]["id"], 12345)
        self.assertEqual(captured["repo"], "owner/repo")
        self.assertEqual(captured["pr_number"], 7)
        self.assertEqual(captured["run_id"], 12345)
        markdown = captured["markdown"]
        self.assertIsInstance(markdown, str)
        self.assertTrue(markdown.startswith("# CI Failure Report"))
        self.assertIn("## Run Overview", markdown)
        self.assertIn("## Quick Actions", markdown)
        self.assertFalse(markdown.lstrip().startswith("{"))
        self.assertIs(captured["warnings"], report.warnings)

    def test_comment_failure_still_emits_json_and_exits_zero(self):
        report = _make_report(pr=_make_pr(7))

        def failing_upsert(client, repo, pr_number, run_id, markdown_report, *, warnings=None):
            assert warnings is not None
            warnings.append(
                ReportWarning(
                    source="comment",
                    message=(
                        "Could not publish PR comment for run 12345: 403. "
                        "The report was still generated."
                    ),
                )
            )
            return None

        console, echo, exit_code = _invoke_run_command(
            report,
            json_output=True,
            comment=True,
            upsert_kwargs={"side_effect": failing_upsert},
        )
        self.assertIsNone(exit_code)
        echo.assert_called_once()
        payload = json.loads(echo.call_args.args[0])
        self.assertEqual(payload["run"]["id"], 12345)
        comment_warnings = [
            warning for warning in payload["warnings"] if warning["source"] == "comment"
        ]
        self.assertEqual(len(comment_warnings), 1)
        self.assertIn("The report was still generated.", comment_warnings[0]["message"])
        self.assertIn("Warning [comment]:", str(console.print.call_args_list))

    def test_comment_without_pr_still_emits_json_and_exits_zero(self):
        report = _make_report(pr=None)

        def unexpected_upsert(*args, **kwargs):
            raise AssertionError("upsert must not run without a PR")

        console, echo, exit_code = _invoke_run_command(
            report,
            json_output=True,
            comment=True,
            find_pr_kwargs={"return_value": None},
            upsert_kwargs={"side_effect": unexpected_upsert},
        )
        self.assertIsNone(exit_code)
        echo.assert_called_once()
        payload = json.loads(echo.call_args.args[0])
        self.assertEqual(payload["run"]["id"], 12345)
        comment_warnings = [
            warning for warning in payload["warnings"] if warning["source"] == "comment"
        ]
        self.assertEqual(len(comment_warnings), 1)
        self.assertIn(
            "No pull request is associated with run 12345", comment_warnings[0]["message"]
        )
        self.assertIn("Warning [comment]:", str(console.print.call_args_list))


if __name__ == "__main__":
    unittest.main()
