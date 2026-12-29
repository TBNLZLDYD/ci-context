"""End-to-end tests for local, offline log analysis (REQ-3).

Covers the pure offline helpers and the `ci-context log` CLI: file/stdin
parity, GitHub/cache isolation, encoding and read errors, exit codes,
language filters, raw-line limits, color, marker cleanup, truncation, and
real Python/Node/Go fixture regressions.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from typer.testing import CliRunner

from ci_context.analysis.fingerprint import compute_fingerprint
from ci_context.analysis.normalizer import TRUNCATION_MARKER, truncate_log
from ci_context.analysis.patterns import ErrorPattern, reset_user_patterns
from ci_context.cache.db import cache_path
from ci_context.cli.main import app
from ci_context.config import Config
from ci_context.offline import (
    OfflineLogError,
    analyze_log_text,
    analyze_offline,
    decode_log,
)
from ci_context.output.offline_renderer import render_offline_report

FIXTURES_DIR = Path(__file__).parent / "fixtures"

# The offline JSON schema is intentionally GitHub-free; pin the exact keys so a
# future change cannot quietly add commit/PR/history/quick-actions stubs.
OFFLINE_TOP_LEVEL_KEYS = {
    "mode",
    "schema_version",
    "source",
    "encoding",
    "language",
    "error_count",
    "errors",
    "message",
}
OFFLINE_ERROR_KEYS = {
    "error_type",
    "message",
    "file_location",
    "confidence",
    "raw_lines",
    "occurrence_count",
    "step_name",
    "fingerprint",
}
GITHUB_SECTIONS = (
    "Commit Context",
    "PR Context",
    "History Pattern",
    "Quick Actions",
)

MIXED_LANGUAGE_LOG = (
    "Traceback (most recent call last):\n"
    '  File "app.py", line 3, in <module>\n'
    '    raise ValueError("bad")\n'
    "ValueError: bad\n"
    "\n"
    "Error: Cannot find module './utils'\n"
    "    at Object.<anonymous> (/app/src/index.js:10:25)\n"
)

TRACE_WITH_MANY_FRAMES = (
    "Traceback (most recent call last):\n"
    '  File "a.py", line 1, in outer\n'
    "    first_marker()\n"
    '  File "a.py", line 2, in middle\n'
    "    second_marker()\n"
    '  File "a.py", line 3, in inner\n'
    "    third_marker()\n"
    "ValueError: boom\n"
)


def _load_fixture_bytes(name: str) -> bytes:
    return (FIXTURES_DIR / name).read_bytes()


def _invoke_cli(
    args: list[str],
    *,
    input_data: bytes | str | None = None,
    config: Config | None = None,
) -> Any:
    """Invoke the CLI with config/pattern state isolated from the host machine."""
    runner = CliRunner()
    with patch("ci_context.cli.log.load_config", return_value=config or Config()):
        try:
            return runner.invoke(app, args, input=input_data)
        finally:
            reset_user_patterns()


class _OfflineCliTestCase(unittest.TestCase):
    """Base case providing a temporary directory for log files."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)

    def write_log(self, name: str, data: bytes | str) -> Path:
        path = self.tmp_path / name
        path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
        return path


class TestOfflineInputParity(_OfflineCliTestCase):
    """The same log must analyze identically from a file path and stdin."""

    def test_file_and_stdin_json_have_identical_errors(self) -> None:
        data = _load_fixture_bytes("python_traceback.log")
        path = self.write_log("build.log", data)

        file_result = _invoke_cli(["log", str(path), "--json"])
        stdin_result = _invoke_cli(["log", "-", "--json"], input_data=data)

        self.assertEqual(file_result.exit_code, 0, file_result.output)
        self.assertEqual(stdin_result.exit_code, 0, stdin_result.output)
        file_payload = json.loads(file_result.stdout)
        stdin_payload = json.loads(stdin_result.stdout)
        self.assertTrue(file_payload["errors"])
        self.assertEqual(file_payload["errors"], stdin_payload["errors"])
        self.assertEqual(file_payload["error_count"], stdin_payload["error_count"])
        self.assertEqual(file_payload["source"], str(path))
        self.assertEqual(stdin_payload["source"], "stdin")

    def test_lf_file_matches_crlf_stdin_bytes(self) -> None:
        raw = _load_fixture_bytes("python_traceback.log")
        lf = raw.replace(b"\r\n", b"\n")
        crlf = lf.replace(b"\n", b"\r\n")
        path = self.write_log("lf.log", lf)

        file_result = _invoke_cli(["log", str(path), "--json"])
        stdin_result = _invoke_cli(["log", "-", "--json"], input_data=crlf)

        self.assertEqual(file_result.exit_code, 0, file_result.output)
        self.assertEqual(stdin_result.exit_code, 0, stdin_result.output)
        self.assertEqual(
            json.loads(file_result.stdout)["errors"],
            json.loads(stdin_result.stdout)["errors"],
        )

    def test_piped_text_stdin_is_decoded_as_utf8(self) -> None:
        text = _load_fixture_bytes("go_errors.log").replace(b"\r\n", b"\n").decode()
        result = _invoke_cli(["log", "-", "--json"], input_data=text)

        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["source"], "stdin")
        self.assertGreater(payload["error_count"], 0)


class TestOfflineIsolation(_OfflineCliTestCase):
    """Offline mode must never touch GitHub, auth, or the local cache."""

    def test_cli_needs_no_network_token_or_cache(self) -> None:
        data = _load_fixture_bytes("python_traceback.log")
        path = self.write_log("build.log", data)
        cache_root = self.tmp_path / "cache"
        env_key = "LOCALAPPDATA" if os.name == "nt" else "XDG_CACHE_HOME"
        failure = AssertionError("offline mode must not touch GitHub or the cache")

        with patch.dict(os.environ, {env_key: str(cache_root)}):
            self.assertFalse(cache_path().exists())
            with (
                patch("ci_context.github.client.GitHubClient", side_effect=failure),
                patch("ci_context.github.auth.resolve_token", side_effect=failure),
                patch("ci_context.cache.db.get_connection", side_effect=failure),
            ):
                result = _invoke_cli(["log", str(path), "--json"])
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertFalse(cache_path().exists())
            self.assertFalse(cache_root.exists())

        payload = json.loads(result.stdout)
        self.assertEqual(payload["mode"], "offline")
        self.assertGreater(payload["error_count"], 0)

    def test_json_has_only_offline_fields_and_fingerprints(self) -> None:
        data = _load_fixture_bytes("python_traceback.log")
        path = self.write_log("build.log", data)
        result = _invoke_cli(["log", str(path), "--json"])

        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["mode"], "offline")
        self.assertTrue(payload["schema_version"])
        self.assertEqual(set(payload), OFFLINE_TOP_LEVEL_KEYS)
        self.assertEqual(payload["encoding"], "utf-8")
        self.assertIsNone(payload["language"])
        self.assertEqual(payload["error_count"], len(payload["errors"]))
        for forbidden in ("commit", "pr", "history", "quick_actions", "run"):
            self.assertNotIn(forbidden, payload)

        for error in payload["errors"]:
            self.assertEqual(set(error), OFFLINE_ERROR_KEYS)
            self.assertRegex(error["fingerprint"], r"^[0-9a-f]{16}$")

        report = analyze_offline(data, source=str(path))
        self.assertEqual(
            [compute_fingerprint(error) for error in report.errors],
            [error["fingerprint"] for error in payload["errors"]],
        )
        self.assertNotIn("\x1b[", result.stdout)

    def test_terminal_output_has_no_github_sections(self) -> None:
        data = _load_fixture_bytes("python_traceback.log")
        path = self.write_log("build.log", data)
        result = _invoke_cli(["log", str(path), "--no-color"])

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("Offline Mode", result.stdout)
        self.assertIn("Offline Log Analysis", result.stdout)
        self.assertIn("Extracted Errors", result.stdout)
        for section in GITHUB_SECTIONS:
            self.assertNotIn(section, result.stdout)
        self.assertNotIn("github.com", result.stdout)


class TestCustomConfigPatterns(_OfflineCliTestCase):
    """Custom extraction rules still come from local config in offline mode."""

    def test_user_pattern_from_config_is_applied(self) -> None:
        pattern = ErrorPattern(
            name="Custom Oops",
            language="acme",
            start_pattern=re.compile(r"^OOPS:"),
            message_pattern=re.compile(r"^OOPS:\s*(.+)$"),
            location_pattern=re.compile(r"\((.+?)\)"),
            end_condition="next_start",
        )
        path = self.write_log("custom.log", "OOPS: custom failure (src/x.py:9)\n")
        result = _invoke_cli(
            ["log", str(path), "--language", "acme", "--json"],
            config=Config(patterns=[pattern]),
        )

        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["language"], "acme")
        self.assertEqual(len(payload["errors"]), 1)
        error = payload["errors"][0]
        self.assertEqual(error["error_type"], "Custom Oops")
        self.assertEqual(error["message"], "custom failure (src/x.py:9)")
        self.assertEqual(error["file_location"], "src/x.py:9")


class TestEncodingAndReadErrors(_OfflineCliTestCase):
    """Encoding flags, BOM handling, and user-actionable failures."""

    def test_utf8_bom_is_stripped(self) -> None:
        data = b"\xef\xbb\xbfValueError: bom-marker\n"
        path = self.write_log("bom.log", data)
        result = _invoke_cli(["log", str(path), "--json"])

        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["encoding"], "utf-8")
        self.assertEqual(
            [error["message"] for error in payload["errors"]],
            ["ValueError: bom-marker"],
        )
        self.assertNotIn("\ufeff", result.stdout)
        self.assertEqual(decode_log(data), "ValueError: bom-marker\n")

    def test_cp1252_requires_flag_then_decodes_without_garbling(self) -> None:
        data = "ValueError: café résumé\n".encode("cp1252")
        path = self.write_log("cp1252.log", data)

        default = _invoke_cli(["log", str(path), "--json"])
        self.assertEqual(default.exit_code, 1)
        self.assertEqual(default.stdout, "")
        self.assertIn("--encoding", default.output)
        self.assertIn("Could not decode", default.output)
        self.assertNotIn("Traceback (most recent call last)", default.output)

        decoded = _invoke_cli(["log", str(path), "--encoding", "cp1252", "--json"])
        self.assertEqual(decoded.exit_code, 0, decoded.output)
        payload = json.loads(decoded.stdout)
        self.assertEqual(payload["encoding"], "cp1252")
        self.assertEqual(
            [error["message"] for error in payload["errors"]],
            ["ValueError: café résumé"],
        )
        self.assertNotIn("\ufffd", decoded.stdout)

        stdin = _invoke_cli(
            ["log", "-", "--encoding", "cp1252", "--json"], input_data=data
        )
        self.assertEqual(stdin.exit_code, 0, stdin.output)
        self.assertEqual(
            json.loads(stdin.stdout)["errors"], payload["errors"]
        )

    def test_utf16_file_and_stdin_decode_with_flag(self) -> None:
        data = "ValueError: unicode-marker\n".encode("utf-16")
        path = self.write_log("utf16.log", data)

        default = _invoke_cli(["log", str(path), "--json"])
        self.assertEqual(default.exit_code, 1)
        self.assertEqual(default.stdout, "")
        self.assertIn("--encoding", default.output)

        result = _invoke_cli(["log", str(path), "--encoding", "utf-16", "--json"])
        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["encoding"], "utf-16")
        self.assertEqual(
            [error["message"] for error in payload["errors"]],
            ["ValueError: unicode-marker"],
        )
        self.assertNotIn("\ufeff", result.stdout)
        self.assertNotIn("\ufffd", result.stdout)

        stdin = _invoke_cli(
            ["log", "-", "--encoding", "utf-16", "--json"], input_data=data
        )
        self.assertEqual(stdin.exit_code, 0, stdin.output)
        self.assertEqual(json.loads(stdin.stdout)["errors"], payload["errors"])

    def test_unknown_encoding_exits_one_with_actionable_message(self) -> None:
        path = self.write_log("ok.log", "ValueError: x\n")
        result = _invoke_cli(
            ["log", str(path), "--encoding", "definitely-not-a-real-codec"]
        )

        self.assertEqual(result.exit_code, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("Unknown encoding", result.output)
        self.assertIn("cp1252", result.output)
        self.assertNotIn("Traceback (most recent call last)", result.output)
        with self.assertRaises(OfflineLogError):
            decode_log(b"x", "definitely-not-a-real-codec")
        # A NUL makes codecs.lookup raise ValueError instead of LookupError.
        with self.assertRaises(OfflineLogError):
            decode_log(b"x", "\x00")

    def test_non_text_codec_is_reported_as_offline_error(self) -> None:
        path = self.write_log("ok.log", "ValueError: x\n")
        result = _invoke_cli(["log", str(path), "--encoding", "hex"])

        self.assertEqual(result.exit_code, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("not a text encoding", result.output)
        self.assertIn("--encoding", result.output)
        with self.assertRaises(OfflineLogError) as caught:
            decode_log(b"abc", "hex")
        self.assertIn("--encoding", str(caught.exception))

    def test_decode_failure_message_points_at_encoding_flag(self) -> None:
        with self.assertRaises(OfflineLogError) as caught:
            decode_log(b"\xff\xfe\x00", "utf-8")
        message = str(caught.exception)
        self.assertIn("--encoding", message)
        self.assertIn("Could not decode", message)

    def test_missing_file_and_directory_exit_one_without_traceback(self) -> None:
        missing = self.tmp_path / "missing.log"
        directory = self.tmp_path / "a-directory"
        directory.mkdir()

        for target in (missing, directory):
            with self.subTest(target=target.name):
                result = _invoke_cli(["log", str(target)])
                self.assertEqual(result.exit_code, 1)
                self.assertEqual(result.stdout, "")
                self.assertIn("Cannot read log file", result.output)
                self.assertNotIn("Traceback (most recent call last)", result.output)

    def test_analyze_offline_reports_encoding_and_language(self) -> None:
        report = analyze_offline(
            "ValueError: café\n".encode("cp1252"),
            source="build.log",
            encoding="cp1252",
            language="python",
        )
        self.assertEqual(report.source, "build.log")
        self.assertEqual(report.encoding, "cp1252")
        self.assertEqual(report.language, "python")
        self.assertTrue(report.schema_version)
        self.assertEqual(report.mode, "offline")
        self.assertEqual(
            [error.error_type for error in report.errors], ["Python exception"]
        )


class TestEmptyResultsAndLanguage(_OfflineCliTestCase):
    """No-match handling, language filtering, line limits, and color."""

    def test_no_match_exits_zero_with_terminal_hint(self) -> None:
        path = self.write_log("clean.log", "Everything looks fine.\nAll tests passed.\n")
        result = _invoke_cli(["log", str(path), "--no-color"])

        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("No known error patterns matched this log.", result.stdout)
        self.assertIn("Extracted Errors (0 found)", result.stdout)

    def test_no_match_json_has_empty_errors_and_message(self) -> None:
        path = self.write_log("clean.log", "Everything looks fine.\nAll tests passed.\n")
        result = _invoke_cli(["log", str(path), "--json"])

        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["mode"], "offline")
        self.assertEqual(payload["error_count"], 0)
        self.assertEqual(payload["errors"], [])
        self.assertEqual(
            payload["message"], "No known error patterns matched this log."
        )

    def test_language_filter_restricts_extraction(self) -> None:
        path = self.write_log("mixed.log", MIXED_LANGUAGE_LOG)

        unfiltered = json.loads(
            _invoke_cli(["log", str(path), "--json"]).stdout
        )
        self.assertIn("Python Traceback", {e["error_type"] for e in unfiltered["errors"]})
        self.assertIn(
            "Error + stack (Node.js)", {e["error_type"] for e in unfiltered["errors"]}
        )

        python_result = _invoke_cli(
            ["log", str(path), "--language", "python", "--json"]
        )
        self.assertEqual(python_result.exit_code, 0, python_result.output)
        python_payload = json.loads(python_result.stdout)
        self.assertEqual(python_payload["language"], "python")
        self.assertEqual(
            {e["error_type"] for e in python_payload["errors"]},
            {"Python Traceback"},
        )
        self.assertEqual(python_payload["errors"][0]["message"], "bad")

        node_result = _invoke_cli(["log", str(path), "--language", "node", "--json"])
        self.assertEqual(node_result.exit_code, 0, node_result.output)
        node_payload = json.loads(node_result.stdout)
        self.assertEqual(
            {e["error_type"] for e in node_payload["errors"]},
            {"Error + stack (Node.js)"},
        )

        go_result = _invoke_cli(["log", str(path), "--language", "go", "--json"])
        self.assertEqual(go_result.exit_code, 0, go_result.output)
        go_payload = json.loads(go_result.stdout)
        self.assertEqual(go_payload["errors"], [])
        self.assertEqual(go_payload["error_count"], 0)
        self.assertTrue(go_payload["message"])

    def test_language_flag_is_case_insensitive(self) -> None:
        path = self.write_log("mixed.log", MIXED_LANGUAGE_LOG)
        result = _invoke_cli(["log", str(path), "--language", "PYTHON", "--json"])

        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["language"], "python")
        self.assertEqual(
            {e["error_type"] for e in payload["errors"]}, {"Python Traceback"}
        )

    def test_unknown_language_exits_one_with_available_languages(self) -> None:
        path = self.write_log("ok.log", "ValueError: x\n")
        result = _invoke_cli(["log", str(path), "--language", "cobol"])

        self.assertEqual(result.exit_code, 1)
        self.assertEqual(result.stdout, "")
        squashed = re.sub(r"\s+", " ", result.output)
        self.assertIn("Unknown language 'cobol'", squashed)
        self.assertIn("Available languages:", squashed)
        self.assertIn("python", squashed)
        self.assertIn("node", squashed)
        self.assertNotIn("Traceback (most recent call last)", result.output)
        with self.assertRaises(OfflineLogError):
            analyze_log_text("ValueError: x\n", language="cobol")

    def test_error_lines_is_clamped_to_file_raw_lines(self) -> None:
        path = self.write_log("trace.log", TRACE_WITH_MANY_FRAMES)
        five = _invoke_cli(["log", str(path), "--no-color", "--error-lines", "5"])
        hundred = _invoke_cli(
            ["log", str(path), "--no-color", "--error-lines", "100"]
        )

        self.assertEqual(five.exit_code, 0, five.output)
        self.assertEqual(hundred.exit_code, 0, hundred.output)
        self.assertEqual(hundred.stdout, five.stdout)
        self.assertIn("first_marker()", five.stdout)
        self.assertIn("second_marker()", five.stdout)
        self.assertNotIn("third_marker()", five.stdout)

        payload = json.loads(
            _invoke_cli(
                ["log", str(path), "--json", "--error-lines", "100"]
            ).stdout
        )
        self.assertEqual(len(payload["errors"][0]["raw_lines"]), 5)

    def test_error_lines_lower_limit_and_zero(self) -> None:
        path = self.write_log("trace.log", TRACE_WITH_MANY_FRAMES)

        three = _invoke_cli(["log", str(path), "--no-color", "--error-lines", "3"])
        self.assertEqual(three.exit_code, 0, three.output)
        self.assertIn("first_marker()", three.stdout)
        self.assertNotIn("second_marker()", three.stdout)
        self.assertNotIn("third_marker()", three.stdout)

        zero = _invoke_cli(["log", str(path), "--no-color", "--error-lines", "0"])
        self.assertEqual(zero.exit_code, 0, zero.output)
        self.assertNotIn("Traceback (most recent call last):", zero.stdout)
        self.assertNotIn("first_marker()", zero.stdout)
        self.assertIn("Extracted Errors (1 found)", zero.stdout)

    def test_color_is_on_by_default_and_off_with_no_color(self) -> None:
        data = _load_fixture_bytes("python_traceback.log")
        path = self.write_log("build.log", data)

        colored = _invoke_cli(["log", str(path)])
        self.assertEqual(colored.exit_code, 0, colored.output)
        self.assertIn("\x1b[", colored.stdout)

        plain = _invoke_cli(["log", str(path), "--no-color"])
        self.assertEqual(plain.exit_code, 0, plain.output)
        self.assertNotIn("\x1b[", plain.stdout)
        self.assertNotIn("\x1b[", plain.stderr)
        self.assertIn("Extracted Errors (3 found)", plain.stdout)

        json_result = _invoke_cli(["log", str(path), "--json"])
        self.assertEqual(json_result.exit_code, 0, json_result.output)
        self.assertNotIn("\x1b[", json_result.stdout)

    def test_renderer_color_switch(self) -> None:
        report = analyze_offline(
            _load_fixture_bytes("python_traceback.log"), source="build.log"
        )
        self.assertIn("\x1b[", render_offline_report(report))
        self.assertNotIn("\x1b[", render_offline_report(report, no_color=True))


class TestMarkerCleanupAndTruncation(_OfflineCliTestCase):
    """Noise cleaning and the bounded head+tail window for oversized logs."""

    def test_ansi_gha_markers_and_crlf_are_cleaned(self) -> None:
        timestamp = "2026-07-16T10:30:00.1234567Z "
        lines = [
            timestamp + "##[section]Run tests",
            timestamp + "::group::build",
            timestamp + "\x1b[31mValueError: colored-marker\x1b[0m",
            timestamp + "::endgroup::",
            "##[error]ValueError: annotated-marker",
            "##[section]Done",
            "ValueError: plain-marker",
        ]
        data = ("\r\n".join(lines) + "\r\n").encode("utf-8")
        path = self.write_log("noisy.log", data)
        result = _invoke_cli(["log", str(path), "--json"])

        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.stdout)
        messages = {error["message"] for error in payload["errors"]}
        self.assertEqual(
            messages,
            {
                "ValueError: colored-marker",
                "ValueError: annotated-marker",
                "ValueError: plain-marker",
            },
        )
        for error in payload["errors"]:
            self.assertEqual(len(error["raw_lines"]), 1)
            for raw in error["raw_lines"]:
                self.assertNotIn("\x1b[", raw)
                self.assertNotIn("2026-07-16T10:30:00", raw)
                self.assertNotIn("::group::", raw)
                self.assertNotIn("::endgroup::", raw)
                self.assertNotIn("##[error]", raw)
                self.assertNotIn("##[section]", raw)

    def test_truncate_log_keeps_head_tail_and_marker(self) -> None:
        head = (
            "Traceback (most recent call last):\n"
            '  File "head.py", line 1, in run\n'
            "    raise ValueError('boom')\n"
            "ValueError: head-marker\n"
        )
        middle = (
            "Error: Cannot find module 'middle-marker'\n"
            "    at Object.<anonymous> (/app/src/index.js:10:25)\n"
        )
        tail = (
            "Traceback (most recent call last):\n"
            '  File "tail.py", line 1, in run\n'
            "    raise ValueError('boom')\n"
            "ValueError: tail-marker\n"
        )
        lines = [
            *head.splitlines(),
            *(["filler line"] * 1200),
            *middle.splitlines(),
            *(["filler line"] * 1200),
            *tail.splitlines(),
        ]
        text = "\n".join(lines) + "\n"
        self.assertGreater(len(lines), 2000)

        truncated = truncate_log(text)
        skipped = len(text.split("\n")) - 2000
        marker = TRUNCATION_MARKER.format(detail=f"skipped {skipped} lines")
        truncated_lines = truncated.split("\n")
        self.assertEqual(len(truncated_lines), 2001)
        self.assertEqual(truncated_lines[1000], marker)
        self.assertIn("head-marker", truncated)
        self.assertIn("tail-marker", truncated)
        self.assertNotIn("middle-marker", truncated)

        # Sanity check: the middle error is extractable when the log is small.
        small_errors = analyze_log_text(head + middle + tail)
        self.assertTrue(any("middle-marker" in error.message for error in small_errors))

    def test_oversized_log_reports_only_head_and_tail_errors(self) -> None:
        head = (
            "Traceback (most recent call last):\n"
            '  File "head.py", line 1, in run\n'
            "    raise ValueError('boom')\n"
            "ValueError: head-marker\n"
        )
        middle = (
            "Error: Cannot find module 'middle-marker'\n"
            "    at Object.<anonymous> (/app/src/index.js:10:25)\n"
        )
        tail = (
            "Traceback (most recent call last):\n"
            '  File "tail.py", line 1, in run\n'
            "    raise ValueError('boom')\n"
            "ValueError: tail-marker\n"
        )
        lines = [
            *head.splitlines(),
            *(["filler line"] * 1200),
            *middle.splitlines(),
            *(["filler line"] * 1200),
            *tail.splitlines(),
        ]
        path = self.write_log("huge.log", "\n".join(lines) + "\n")
        result = _invoke_cli(["log", str(path), "--json"])

        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.stdout)
        messages = {error["message"] for error in payload["errors"]}
        self.assertEqual(messages, {"head-marker", "tail-marker"})
        self.assertNotIn("middle-marker", messages)
        self.assertLessEqual(payload["error_count"], 10)
        for error in payload["errors"]:
            self.assertLessEqual(len(error["raw_lines"]), 5)


class TestRealFixtureRegressions(_OfflineCliTestCase):
    """Realistic Python, Node, and Go fixture logs extract offline."""

    def _errors_for_fixture(self, name: str) -> list[dict[str, object]]:
        path = self.write_log(name, _load_fixture_bytes(name))
        result = _invoke_cli(["log", str(path), "--json"])
        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["mode"], "offline")
        return payload["errors"]

    def test_python_fixture_regression(self) -> None:
        errors = self._errors_for_fixture("python_traceback.log")
        by_type = {error["error_type"]: error for error in errors}

        self.assertEqual(
            set(by_type),
            {"Python Traceback", "FAILED (pytest)", "ModuleNotFoundError"},
        )
        traceback_error = by_type["Python Traceback"]
        self.assertIn("invalid literal for int()", str(traceback_error["message"]))
        self.assertEqual(traceback_error["file_location"], "src/parser.py:42")
        self.assertEqual(traceback_error["confidence"], "high")
        self.assertEqual(traceback_error["occurrence_count"], 2)
        module_error = by_type["ModuleNotFoundError"]
        self.assertIn("No module named 'requests'", str(module_error["message"]))
        self.assertIsNone(module_error["file_location"])

    def test_node_fixture_regression(self) -> None:
        errors = self._errors_for_fixture("node_errors.log")
        by_type = {error["error_type"]: error for error in errors}

        self.assertEqual(
            set(by_type), {"Error + stack (Node.js)", "npm ERR!", "Jest FAIL"}
        )
        node_error = by_type["Error + stack (Node.js)"]
        self.assertEqual(node_error["message"], "Cannot find module './utils'")
        self.assertEqual(
            node_error["file_location"], "/home/runner/project/src/index.js:10"
        )
        self.assertEqual(by_type["npm ERR!"]["message"], 'missing script: "build"')
        self.assertEqual(
            by_type["Jest FAIL"]["file_location"],
            "src/__tests__/api.test.js",
        )

    def test_go_fixture_regression(self) -> None:
        errors = self._errors_for_fixture("go_errors.log")
        by_type = {error["error_type"]: error for error in errors}

        self.assertEqual(set(by_type), {"Go panic", "Go build error"})
        panic_error = by_type["Go panic"]
        self.assertIn("index out of range [5]", str(panic_error["message"]))
        self.assertIn("handler.go:87", str(panic_error["file_location"]))
        build_error = by_type["Go build error"]
        self.assertEqual(build_error["message"], "undefined: someFunc")
        self.assertEqual(build_error["file_location"], "./main.go:10")

    def test_no_errors_fixture_exits_zero(self) -> None:
        path = self.write_log("no_errors.log", _load_fixture_bytes("no_errors.log"))
        result = _invoke_cli(["log", str(path), "--json"])

        self.assertEqual(result.exit_code, 0, result.output)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["errors"], [])
        self.assertEqual(payload["error_count"], 0)
        self.assertTrue(payload["message"])


class TestLogUsageExitCodes(unittest.TestCase):
    """FR-3.6 requires usage errors for `log` to exit 1, not Click's default 2."""

    def test_missing_path_exits_one(self) -> None:
        result = _invoke_cli(["log"])
        self.assertEqual(result.exit_code, 1)
        self.assertIn("Usage", result.output)
        self.assertNotIn("Traceback", result.output)

    def test_invalid_option_value_exits_one(self) -> None:
        result = _invoke_cli(
            ["log", "tests/fixtures/no_errors.log", "--error-lines", "abc"]
        )
        self.assertEqual(result.exit_code, 1)
        self.assertNotIn("Traceback", result.output)

    def test_unknown_option_exits_one(self) -> None:
        result = _invoke_cli(
            ["log", "tests/fixtures/no_errors.log", "--bogus-option"]
        )
        self.assertEqual(result.exit_code, 1)
        self.assertNotIn("Traceback", result.output)

    def test_help_still_exits_zero(self) -> None:
        result = _invoke_cli(["log", "--help"])
        self.assertEqual(result.exit_code, 0)
        # Rich can style each option-name fragment separately (for example
        # "--" and "encoding" with ANSI resets between them), so assert against
        # escape-free text rather than the colored terminal representation.
        clean_output = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
        self.assertIn("--encoding", clean_output)


if __name__ == "__main__":
    unittest.main()
