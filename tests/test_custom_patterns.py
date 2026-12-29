"""Tests for merging and extracting user-defined error patterns.

Covers config-loaded custom rules, built-in overrides, idempotent re-apply,
reset, the PRD's copy-paste example, CLI `ci-context log` behavior, and the
resource-safety timing guard for rejected catastrophic regexes.
"""

from __future__ import annotations

import json
import re
import tempfile
import time
import unittest
from pathlib import Path
from typing import Literal

from typer.testing import CliRunner

from ci_context.analysis.extractor import extract_errors
from ci_context.analysis.patterns import (
    ErrorPattern,
    apply_user_patterns,
    get_languages,
    get_patterns,
    reset_user_patterns,
)
from ci_context.cli.main import app
from ci_context.config import Config, load_config

TOKEN = "ghp_pattern_test_token"

PRD_EXAMPLE_CONFIG = r'''token = "ghp_prd_example"

[[patterns]]
name = "Rust panic"
language = "rust"
start_pattern = "thread '.*' panicked at"
message_pattern = "panicked at '(.+)'"
location_pattern = '([^:]+):(\d+):(\d+)'
'''

INTERNAL_RULE_FIELDS: dict[str, object] = {
    "name": "Internal build failure",
    "language": "internal",
    "start_pattern": "^BUILD FAILED:",
    "message_pattern": r"(?m)^BUILD FAILED:[ \t]*(.+)$",
    "location_pattern": r"at (.+?):(\d+)",
    "end_condition": "blank_line",
}


def _toml_rule(fields: dict[str, object]) -> str:
    """Serialize one [[patterns]] entry, writing regexes as TOML literal strings."""
    lines = ["[[patterns]]"]
    for key, value in fields.items():
        if isinstance(value, bool):
            lines.append(f"{key} = {'true' if value else 'false'}")
        elif isinstance(value, int):
            lines.append(f"{key} = {value}")
        else:
            text = str(value)
            assert "'" not in text, "test helper writes TOML literal strings"
            lines.append(f"{key} = '{text}'")
    return "\n".join(lines) + "\n"


def _config_env(root: Path) -> dict[str, str]:
    """Point both platform config locations at one temp root."""
    return {"APPDATA": str(root), "XDG_CONFIG_HOME": str(root)}


def _make_pattern(
    name: str,
    language: str,
    start: str,
    message: str,
    *,
    location: str | None = None,
    end_condition: str = "next_start",
    block_size: int = 1,
    end_pattern: str | None = None,
    context_pattern: str | None = None,
    location_select: Literal["first", "last"] = "first",
) -> ErrorPattern:
    return ErrorPattern(
        name=name,
        language=language,
        start_pattern=re.compile(start),
        message_pattern=re.compile(message),
        location_pattern=re.compile(location) if location is not None else None,
        end_condition=end_condition,
        block_size=block_size,
        end_pattern=re.compile(end_pattern) if end_pattern is not None else None,
        context_pattern=(
            re.compile(context_pattern) if context_pattern is not None else None
        ),
        location_select=location_select,
    )


def _snapshot() -> dict[str, list[tuple[str, str, str]]]:
    """Capture names and regexes for every registered language."""
    return {
        language: [
            (
                pattern.name,
                pattern.start_pattern.pattern,
                pattern.message_pattern.pattern,
            )
            for pattern in get_patterns(language)
        ]
        for language in get_languages()
    }


class TestPatternRegistry(unittest.TestCase):
    """User-pattern merging: override, append, idempotence, reset."""

    def setUp(self) -> None:
        reset_user_patterns()
        self.addCleanup(reset_user_patterns)
        self.baseline = _snapshot()

    def test_new_languages_are_registered(self) -> None:
        languages = get_languages()
        self.assertEqual(languages, sorted(languages))
        for language in ("rust", "csharp", "ruby", "php"):
            self.assertIn(language, languages)
            self.assertTrue(get_patterns(language))
        for language in ("python", "node", "go", "java", "shell", "generic"):
            self.assertIn(language, languages)

    def test_apply_appends_rule_without_touching_other_languages(self) -> None:
        custom = _make_pattern(
            "Internal build failure",
            "internal",
            r"^BUILD FAILED:",
            r"^BUILD FAILED:\s*(.+)$",
            location=r"at (.+?):(\d+)",
        )
        apply_user_patterns([custom])
        after = _snapshot()
        for language, entries in self.baseline.items():
            self.assertEqual(after[language], entries, language)
        self.assertEqual(list(after), sorted([*self.baseline, "internal"]))
        self.assertEqual(len(after["internal"]), 1)
        self.assertEqual(after["internal"][0][0], "Internal build failure")
        self.assertEqual(after["internal"][0][1], custom.start_pattern.pattern)

        errors = extract_errors("BUILD FAILED: disk full at tools/build.ini:12\n")
        self.assertEqual([e.error_type for e in errors], ["Internal build failure"])
        self.assertEqual(errors[0].message, "disk full at tools/build.ini:12")
        self.assertEqual(errors[0].file_location, "tools/build.ini:12")
        self.assertEqual(errors[0].confidence, "high")

    def test_same_language_same_name_overrides_builtin(self) -> None:
        override = _make_pattern(
            "Rust panic (legacy)",
            "rust",
            r"^CUSTOM PANIC:",
            r"(?m)^CUSTOM PANIC:[ \t]*(.+)$",
            location=r"at (.+?\.rs):(\d+)",
            end_condition="blank_line",
        )
        apply_user_patterns([override])
        after = _snapshot()
        self.assertEqual(
            [name for name, _, _ in after["rust"]],
            [name for name, _, _ in self.baseline["rust"]],
        )
        replaced = [entry for entry in after["rust"] if entry[0] == "Rust panic (legacy)"]
        self.assertEqual(len(replaced), 1)
        self.assertEqual(replaced[0][1], r"^CUSTOM PANIC:")
        for language, entries in self.baseline.items():
            if language != "rust":
                self.assertEqual(after[language], entries, language)

        errors = extract_errors(
            "CUSTOM PANIC: disk full\n  at src/worker.rs:42\n\n",
            language="rust",
        )
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].error_type, "Rust panic (legacy)")
        self.assertEqual(errors[0].message, "disk full")
        self.assertEqual(errors[0].file_location, "src/worker.rs:42")
        self.assertEqual(errors[0].confidence, "high")

        # The replaced built-in must no longer claim its former format.
        legacy_log = "thread 'main' panicked at 'old panic', src/old.rs:10:5\n"
        self.assertEqual(extract_errors(legacy_log, language="rust"), [])

    def test_override_replaces_all_duplicate_builtin_entries(self) -> None:
        """Node has two built-ins under one name; both must be replaced."""
        before = [
            p for p in get_patterns("node") if p.name == "Error + stack (Node.js)"
        ]
        self.assertEqual(len(before), 2)
        override = _make_pattern(
            "Error + stack (Node.js)",
            "node",
            r"^CUSTOM NODE FAIL:",
            r"^CUSTOM NODE FAIL:\s*(.+)$",
        )
        apply_user_patterns([override])
        after = [
            p for p in get_patterns("node") if p.name == "Error + stack (Node.js)"
        ]
        self.assertEqual(len(after), 1)
        self.assertEqual(after[0].start_pattern.pattern, r"^CUSTOM NODE FAIL:")

        js_log = (
            "TypeError: Cannot read properties of undefined (reading 'x')\n"
            "    at Object.<anonymous> (/app/src/index.js:10:5)\n"
        )
        self.assertEqual(extract_errors(js_log, language="node"), [])
        errors = extract_errors(
            "CUSTOM NODE FAIL: boom at /app/index.js:1:1\n",
            language="node",
        )
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].error_type, "Error + stack (Node.js)")
        self.assertEqual(errors[0].message, "boom at /app/index.js:1:1")

    def test_same_name_in_other_language_does_not_override(self) -> None:
        custom = _make_pattern(
            "Rust panic (legacy)",
            "internal",
            r"^OTHER PANIC:",
            r"^OTHER PANIC:\s*(.+)$",
        )
        apply_user_patterns([custom])
        after = _snapshot()
        self.assertEqual(after["rust"], self.baseline["rust"])
        self.assertEqual(after["internal"][0][0], "Rust panic (legacy)")
        self.assertEqual(after["internal"][0][1], r"^OTHER PANIC:")

    def test_repeated_apply_is_idempotent(self) -> None:
        rules = [
            _make_pattern(
                "Internal build failure",
                "internal",
                r"^BUILD FAILED:",
                r"^BUILD FAILED:\s*(.+)$",
            ),
            _make_pattern(
                "Rust panic (legacy)",
                "rust",
                r"^CUSTOM PANIC:",
                r"^CUSTOM PANIC:\s*(.+)$",
            ),
        ]
        apply_user_patterns(rules)
        once = _snapshot()
        apply_user_patterns(rules)
        twice = _snapshot()
        self.assertEqual(twice, once)
        self.assertEqual(
            sum(
                1
                for pattern in get_patterns("internal")
                if pattern.name == "Internal build failure"
            ),
            1,
        )
        self.assertEqual(
            sum(
                1
                for pattern in get_patterns("rust")
                if pattern.name == "Rust panic (legacy)"
            ),
            1,
        )

    def test_apply_empty_restores_builtin_only_registry(self) -> None:
        apply_user_patterns(
            [
                _make_pattern(
                    "Internal build failure",
                    "internal",
                    r"^BUILD FAILED:",
                    r"^BUILD FAILED:\s*(.+)$",
                )
            ]
        )
        self.assertIn("internal", get_languages())
        apply_user_patterns([])
        self.assertEqual(_snapshot(), self.baseline)
        self.assertNotIn("internal", get_languages())

    def test_reset_restores_builtins(self) -> None:
        custom = _make_pattern(
            "Internal build failure",
            "internal",
            r"^BUILD FAILED:",
            r"^BUILD FAILED:\s*(.+)$",
        )
        apply_user_patterns([custom])
        self.assertIn("internal", get_languages())
        reset_user_patterns()
        self.assertEqual(_snapshot(), self.baseline)
        self.assertNotIn("internal", get_languages())


class TestUserPatternFromConfig(unittest.TestCase):
    """Rules loaded from TOML extract errors with the documented semantics."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.config_file = self.root / "config.toml"
        reset_user_patterns()
        self.addCleanup(reset_user_patterns)

    def _apply_text(self, text: str) -> Config:
        self.config_file.write_text(text, encoding="utf-8")
        config = load_config(self.config_file)
        apply_user_patterns(config.patterns)
        return config

    def test_prd_example_is_accepted_and_extracts_an_error(self) -> None:
        """The documented 3-group location example copies directly and works."""
        config = self._apply_text(PRD_EXAMPLE_CONFIG)
        self.assertEqual(config.token, "ghp_prd_example")
        self.assertEqual(config.warnings, [])
        self.assertEqual(len(config.patterns), 1)
        pattern = config.patterns[0]
        self.assertEqual(pattern.name, "Rust panic")
        self.assertEqual(pattern.language, "rust")
        self.assertEqual(pattern.location_pattern.groups, 3)
        self.assertEqual(
            pattern.extract_message("thread 'main' panicked at 'boom', src/main.rs:10:5"),
            "boom",
        )
        self.assertEqual(pattern.extract_location("src/main.rs:10:5"), "src/main.rs:10")

        errors = extract_errors("src/main.rs:10:5: thread 'main' panicked at 'boom'\n")
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].error_type, "Rust panic")
        self.assertEqual(errors[0].message, "boom")
        self.assertEqual(errors[0].file_location, "src/main.rs:10")
        self.assertEqual(errors[0].confidence, "high")

    def test_custom_rule_extracts_message_location_and_confidence(self) -> None:
        text = f'token = "{TOKEN}"\n\n' + _toml_rule(INTERNAL_RULE_FIELDS)
        config = self._apply_text(text)
        self.assertEqual(config.warnings, [])
        log = "BUILD FAILED: missing dependency foo\n  at tools/build.ini:12\n\n"

        errors = extract_errors(log)
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].error_type, "Internal build failure")
        self.assertEqual(errors[0].message, "missing dependency foo")
        self.assertEqual(errors[0].file_location, "tools/build.ini:12")
        self.assertEqual(errors[0].confidence, "high")

        explicit = extract_errors(log, language="internal")
        self.assertEqual(
            [(e.error_type, e.message, e.file_location, e.confidence) for e in explicit],
            [("Internal build failure", "missing dependency foo", "tools/build.ini:12", "high")],
        )

    def test_location_pattern_group_counts(self) -> None:
        cases = [
            ("zero groups", r"at \S+\.log", "at /var/log/app.log"),
            ("one group", r"at (\S+)", "/var/log/app.log:42"),
            ("two groups", r"at ([^:]+):(\d+)", "/var/log/app.log:42"),
        ]
        for case_name, location, expected in cases:
            with self.subTest(case=case_name):
                fields = {
                    "name": f"Internal error ({case_name})",
                    "language": "internal",
                    "start_pattern": "^ERR:",
                    "message_pattern": r"^ERR:\s*(.+)$",
                    "location_pattern": location,
                }
                text = f'token = "{TOKEN}"\n\n' + _toml_rule(fields)
                config = self._apply_text(text)
                self.assertEqual(config.warnings, [])
                errors = extract_errors("ERR: boom at /var/log/app.log:42\n")
                self.assertEqual(len(errors), 1)
                self.assertEqual(errors[0].file_location, expected)
                self.assertEqual(errors[0].confidence, "high")

    def test_optional_fields_parse_and_defaults_apply(self) -> None:
        minimal_fields = {
            "name": "Minimal rule",
            "language": "INTERNAL",
            "start_pattern": "^MIN:",
            "message_pattern": r"^MIN:\s*(.+)$",
        }
        text = f'token = "{TOKEN}"\n\n' + _toml_rule(minimal_fields)
        config = self._apply_text(text)
        self.assertEqual(config.warnings, [])
        minimal = config.patterns[0]
        self.assertEqual(minimal.language, "internal")
        self.assertEqual(minimal.end_condition, "next_start")
        self.assertEqual(minimal.block_size, 1)
        self.assertIsNone(minimal.end_pattern)
        self.assertIsNone(minimal.context_pattern)
        self.assertIsNone(minimal.location_pattern)
        self.assertEqual(minimal.location_select, "first")

        full_fields = {
            "name": "Full fields",
            "language": "internal",
            "start_pattern": "^BEGIN:",
            "message_pattern": r"(?m)^detail: (.+)$",
            "location_pattern": r"at (.+?):(\d+)",
            "end_condition": "fixed_lines",
            "block_size": 3,
            "end_pattern": "^STOP$",
            "context_pattern": r"(?m)^BEGIN:",
            "location_select": "last",
        }
        text = f'token = "{TOKEN}"\n\n' + _toml_rule(full_fields)
        config = self._apply_text(text)
        self.assertEqual(config.warnings, [])
        full = config.patterns[0]
        self.assertEqual(full.end_condition, "fixed_lines")
        self.assertEqual(full.block_size, 3)
        self.assertEqual(full.end_pattern.pattern, "^STOP$")
        self.assertEqual(full.context_pattern.pattern, r"(?m)^BEGIN:")
        self.assertEqual(full.location_select, "last")

    def test_fixed_lines_block_size_controls_collected_lines(self) -> None:
        fields = {
            "name": "Fixed block",
            "language": "internal",
            "start_pattern": "^FIX:",
            "message_pattern": r"(?m)^msg: (.+)$",
            "location_pattern": r"at (.+?):(\d+)",
            "end_condition": "fixed_lines",
            "block_size": 2,
        }
        self._apply_text(f'token = "{TOKEN}"\n\n' + _toml_rule(fields))
        log = "FIX:\nmsg: boom\nat src/app.ts:7\nat src/ignore.ts:99\n"

        errors = extract_errors(log, language="internal")
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].error_type, "Fixed block")
        self.assertEqual(errors[0].message, "boom")
        self.assertIsNone(errors[0].file_location)
        self.assertEqual(errors[0].confidence, "medium")

    def test_end_pattern_and_location_select_last(self) -> None:
        fields = {
            "name": "Stopped block",
            "language": "internal",
            "start_pattern": "^BEGIN:",
            "message_pattern": r"(?m)^detail: (.+)$",
            "location_pattern": r"at (.+?):(\d+)",
            "end_condition": "eof",
            "end_pattern": "^STOP$",
            "location_select": "last",
        }
        self._apply_text(f'token = "{TOKEN}"\n\n' + _toml_rule(fields))
        log = (
            "BEGIN:\n"
            "detail: boom\n"
            "at src/first.ts:10\n"
            "at src/second.ts:20\n"
            "STOP\n"
            "at src/after.ts:30\n"
        )

        errors = extract_errors(log, language="internal")
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0].error_type, "Stopped block")
        self.assertEqual(errors[0].message, "boom")
        self.assertEqual(errors[0].file_location, "src/second.ts:20")
        self.assertEqual(errors[0].confidence, "high")

    def test_context_pattern_is_required_in_automatic_mode(self) -> None:
        fields = {
            "name": "Context gated",
            "language": "internal",
            "start_pattern": "^GATED:",
            "message_pattern": r"(?m)^GATED:[ \t]*(.+)$",
            "context_pattern": r"(?m)^evidence-ok$",
            "end_condition": "blank_line",
        }
        self._apply_text(f'token = "{TOKEN}"\n\n' + _toml_rule(fields))

        self.assertEqual(extract_errors("GATED: boom\n"), [])
        explicit = extract_errors("GATED: boom\n", language="internal")
        self.assertEqual([e.error_type for e in explicit], ["Context gated"])
        self.assertEqual(explicit[0].message, "boom")
        self.assertEqual(explicit[0].confidence, "medium")

        with_evidence = extract_errors("GATED: boom\nevidence-ok\n\n")
        self.assertEqual([e.error_type for e in with_evidence], ["Context gated"])
        self.assertEqual(with_evidence[0].message, "boom")


class TestLogCommandWithConfig(unittest.TestCase):
    """`ci-context log` loads the user config and reports bad rules as warnings."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        reset_user_patterns()
        self.addCleanup(reset_user_patterns)

    def _write_config(self, text: str) -> None:
        path = self.root / "ci-context" / "config.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _invoke(self, args: list[str]):
        return CliRunner().invoke(app, args, env=_config_env(self.root))

    def test_custom_pattern_from_config_is_applied(self) -> None:
        config_text = f'token = "{TOKEN}"\n\n' + _toml_rule(INTERNAL_RULE_FIELDS)
        self._write_config(config_text)
        log_path = self.root / "build.log"
        log_path.write_text(
            "BUILD FAILED: missing dependency foo\n  at tools/build.ini:12\n\n",
            encoding="utf-8",
        )

        result = self._invoke(["log", str(log_path), "--json"])
        self.assertEqual(result.exit_code, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["error_count"], 1)
        error = payload["errors"][0]
        self.assertEqual(error["error_type"], "Internal build failure")
        self.assertEqual(error["message"], "missing dependency foo")
        self.assertEqual(error["file_location"], "tools/build.ini:12")
        self.assertEqual(error["confidence"], "high")
        self.assertNotIn("Warning [config]", result.stderr)

    def test_invalid_rule_warns_on_stderr_but_command_succeeds(self) -> None:
        broken = {
            "name": "Broken internal rule",
            "language": "internal",
            "start_pattern": "^BROKEN:",
            "message_pattern": "no-capture-group",
        }
        config_text = (
            f'token = "{TOKEN}"\n\n'
            + _toml_rule(broken)
            + "\n"
            + _toml_rule(INTERNAL_RULE_FIELDS)
        )
        self._write_config(config_text)
        log_path = self.root / "build.log"
        log_path.write_text(
            "BUILD FAILED: missing dependency foo\n  at tools/build.ini:12\n\n",
            encoding="utf-8",
        )

        result = self._invoke(["log", str(log_path), "--json"])
        self.assertEqual(result.exit_code, 0, result.stderr)
        # Warnings go to stderr; stdout stays valid JSON for piping.
        self.assertIn("Warning [config]", result.stderr)
        self.assertIn("Broken internal rule", result.stderr)
        self.assertIn("message_pattern", result.stderr)
        self.assertIn("capturing group", result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["error_count"], 1)
        self.assertEqual(payload["errors"][0]["error_type"], "Internal build failure")


class TestRegexSafetyTiming(unittest.TestCase):
    """Rejected catastrophic regexes must not slow large-log extraction."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.config_file = self.root / "config.toml"
        reset_user_patterns()
        self.addCleanup(reset_user_patterns)

    def test_rejected_catastrophic_regex_is_fast_on_large_log(self) -> None:
        for dangerous in ("(a+)+$", "(a|aa)+$"):
            with self.subTest(pattern=dangerous):
                fields = {
                    "name": "Dangerous rule",
                    "language": "internal",
                    "start_pattern": "a",
                    "message_pattern": dangerous,
                }
                text = (
                    f'token = "{TOKEN}"\n\n'
                    + _toml_rule(fields)
                    + "\n"
                    + _toml_rule(INTERNAL_RULE_FIELDS)
                )
                self.config_file.write_text(text, encoding="utf-8")
                # If the dangerous rule survived validation, its "a" start
                # pattern would match every line and the message regex would
                # backtrack catastrophically on each 30-character run.
                log = ("a" * 30 + "\n") * 1000 + "BUILD FAILED: tail error\n"

                started = time.perf_counter()
                config = load_config(self.config_file)
                apply_user_patterns(config.patterns)
                errors = extract_errors(log, language="internal")
                elapsed = time.perf_counter() - started

                self.assertEqual(len(config.warnings), 1, config.warnings)
                self.assertIn("Dangerous rule", config.warnings[0])
                self.assertIn("message_pattern", config.warnings[0])
                self.assertIn("catastrophic backtracking", config.warnings[0])
                self.assertEqual(
                    [p.name for p in config.patterns],
                    ["Internal build failure"],
                )
                self.assertEqual(
                    [e.error_type for e in errors],
                    ["Internal build failure"],
                )
                self.assertIn("tail error", errors[0].message)
                self.assertLess(
                    elapsed,
                    2.0,
                    f"extraction took {elapsed:.3f}s with rejected {dangerous!r}",
                )


if __name__ == "__main__":
    unittest.main()
