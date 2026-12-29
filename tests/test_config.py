"""Tests for the shared configuration layer (config/__init__.py).

Covers platform path resolution, missing/unreadable/malformed files, POSIX
permission warnings, legacy token-only configs, token+pattern coexistence,
resolve_token priority against real config files, per-field validation
downgrades, and the count/length/repetition resource limits.
"""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
import warnings
from pathlib import Path, PurePosixPath, PureWindowsPath
from unittest.mock import MagicMock, patch

from ci_context.config import (
    MAX_REGEX_LENGTH,
    MAX_USER_PATTERNS,
    Config,
    check_config_permissions,
    config_path,
    load_config,
    load_user_patterns,
)
from ci_context.github.auth import resolve_token

TOKEN = "ghp_config_test_token"

VALID_RULE_FIELDS: dict[str, object] = {
    "name": "Valid internal rule",
    "language": "internal",
    "start_pattern": r"^VALID FAIL:",
    "message_pattern": r"^VALID FAIL:\s*(.+)$",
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


def _broken_rule_fields(**overrides: object) -> dict[str, object]:
    fields: dict[str, object] = {
        "name": "Broken rule",
        "language": "internal",
        "start_pattern": "^BROKEN:",
        "message_pattern": r"^BROKEN:\s*(.+)$",
    }
    fields.update(overrides)
    return fields


def _config_env(root: Path) -> dict[str, str]:
    """Point both platform config locations at one temp root."""
    return {"APPDATA": str(root), "XDG_CONFIG_HOME": str(root)}


class TestConfigPath(unittest.TestCase):
    """config_path resolves the per-user file on Windows and POSIX."""

    def _resolve(self, os_name: str, env: dict[str, str], home: str) -> object:
        path_cls = PureWindowsPath if os_name == "nt" else PurePosixPath
        fake_path = MagicMock()
        fake_path.side_effect = lambda value: path_cls(value)
        fake_path.home.return_value = path_cls(home)
        with (
            patch("os.name", os_name),
            patch.dict(os.environ, env, clear=True),
            patch("ci_context.config.Path", fake_path),
        ):
            return config_path()

    def test_windows_uses_appdata(self) -> None:
        result = self._resolve(
            "nt",
            {"APPDATA": r"C:\Users\me\AppData\Roaming"},
            r"C:\Users\me",
        )
        expected = PureWindowsPath(
            r"C:\Users\me\AppData\Roaming\ci-context\config.toml"
        )
        self.assertEqual(result, expected)

    def test_windows_falls_back_to_home_appdata_roaming(self) -> None:
        result = self._resolve("nt", {}, r"C:\Users\me")
        expected = PureWindowsPath(
            r"C:\Users\me\AppData\Roaming\ci-context\config.toml"
        )
        self.assertEqual(result, expected)

    def test_posix_uses_xdg_config_home(self) -> None:
        result = self._resolve(
            "posix",
            {"XDG_CONFIG_HOME": "/xdg/config"},
            "/home/me",
        )
        expected = PurePosixPath("/xdg/config/ci-context/config.toml")
        self.assertEqual(result, expected)

    def test_posix_falls_back_to_home_dot_config(self) -> None:
        result = self._resolve("posix", {}, "/home/me")
        expected = PurePosixPath("/home/me/.config/ci-context/config.toml")
        self.assertEqual(result, expected)

    def test_posix_empty_xdg_config_home_uses_fallback(self) -> None:
        result = self._resolve("posix", {"XDG_CONFIG_HOME": ""}, "/home/me")
        expected = PurePosixPath("/home/me/.config/ci-context/config.toml")
        self.assertEqual(result, expected)

    def test_default_path_ends_with_package_config_file(self) -> None:
        self.assertTrue(
            str(config_path()).replace("\\", "/").endswith("ci-context/config.toml")
        )


class TestLoadConfigFile(unittest.TestCase):
    """Loading, defaults, compatibility, and non-fatal file failures."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.config_file = self.root / "config.toml"

    def _write(self, text: str) -> Path:
        self.config_file.write_text(text, encoding="utf-8")
        return self.config_file

    def test_missing_file_is_empty_config(self) -> None:
        missing = self.root / "does-not-exist.toml"
        config = load_config(missing)
        self.assertEqual(config.path, missing)
        self.assertIsNone(config.token)
        self.assertEqual(config.patterns, [])
        self.assertEqual(config.warnings, [])

    def test_token_only_legacy_config_still_loads(self) -> None:
        path = self._write(f'token = "{TOKEN}"\n')
        config = load_config(path)
        self.assertEqual(config.token, TOKEN)
        self.assertEqual(config.patterns, [])
        self.assertEqual(config.warnings, [])
        self.assertEqual(config.path, path)

    def test_token_and_patterns_load_together(self) -> None:
        text = f'token = "{TOKEN}"\n\n' + _toml_rule(VALID_RULE_FIELDS)
        config = load_config(self._write(text))
        self.assertEqual(config.token, TOKEN)
        self.assertEqual(config.warnings, [])
        self.assertEqual(len(config.patterns), 1)
        self.assertEqual(config.patterns[0].name, "Valid internal rule")
        self.assertEqual(config.patterns[0].language, "internal")

    def test_malformed_toml_is_reported_not_raised(self) -> None:
        path = self._write('token = "unterminated\n')
        config = load_config(path)
        self.assertIsNone(config.token)
        self.assertEqual(config.patterns, [])
        self.assertEqual(len(config.warnings), 1)
        self.assertIn("Failed to parse config file", config.warnings[0])
        self.assertIn(str(path), config.warnings[0])

    def test_unreadable_file_is_reported_not_raised(self) -> None:
        self.config_file.mkdir()
        config = load_config(self.config_file)
        self.assertIsNone(config.token)
        self.assertEqual(config.patterns, [])
        self.assertEqual(len(config.warnings), 1)
        self.assertIn("Cannot read config file", config.warnings[0])

    def test_token_must_be_non_empty_string(self) -> None:
        for raw in ("123", '""', "true"):
            with self.subTest(raw=raw):
                text = f"token = {raw}\n\n" + _toml_rule(VALID_RULE_FIELDS)
                config = load_config(self._write(text))
                self.assertIsNone(config.token)
                self.assertEqual(len(config.patterns), 1)
                self.assertEqual(len(config.warnings), 1)
                self.assertIn("Config field 'token'", config.warnings[0])

    def test_load_user_patterns_returns_patterns_and_warnings(self) -> None:
        text = (
            f'token = "{TOKEN}"\n\n'
            + _toml_rule(_broken_rule_fields(message_pattern="no-group"))
            + "\n"
            + _toml_rule(VALID_RULE_FIELDS)
        )
        patterns, warning_list = load_user_patterns(self._write(text))
        self.assertEqual([p.name for p in patterns], ["Valid internal rule"])
        self.assertEqual(len(warning_list), 1)
        self.assertIn("message_pattern", warning_list[0])

    def test_load_config_checks_permissions(self) -> None:
        path = self._write(f'token = "{TOKEN}"\n')
        with patch("ci_context.config.check_config_permissions") as check:
            config = load_config(path)
        check.assert_called_once_with(path)
        self.assertEqual(config.token, TOKEN)


class TestConfigPermissions(unittest.TestCase):
    """POSIX permission warnings: 0644 warns, 0600 does not."""

    def _fake_path(self, mode: int) -> MagicMock:
        fake = MagicMock()
        fake.stat.return_value.st_mode = mode | stat.S_IFREG
        return fake

    def test_posix_world_readable_warns(self) -> None:
        with (
            patch("os.name", "posix"),
            warnings.catch_warnings(record=True) as caught,
        ):
            warnings.simplefilter("always")
            check_config_permissions(self._fake_path(0o644))
        messages = [
            str(item.message)
            for item in caught
            if issubclass(item.category, UserWarning)
        ]
        self.assertEqual(len(messages), 1)
        self.assertIn("world-readable", messages[0])
        self.assertIn("chmod 600", messages[0])

    def test_posix_owner_only_does_not_warn(self) -> None:
        with (
            patch("os.name", "posix"),
            warnings.catch_warnings(record=True) as caught,
        ):
            warnings.simplefilter("always")
            check_config_permissions(self._fake_path(0o600))
        messages = [
            str(item.message)
            for item in caught
            if issubclass(item.category, UserWarning)
        ]
        self.assertEqual(messages, [])

    def test_windows_skips_stat(self) -> None:
        fake = self._fake_path(0o644)
        with patch("os.name", "nt"):
            check_config_permissions(fake)
        fake.stat.assert_not_called()

    def test_stat_failure_is_silently_ignored(self) -> None:
        fake = self._fake_path(0o644)
        fake.stat.side_effect = OSError("file vanished")
        with patch("os.name", "posix"):
            check_config_permissions(fake)

    @unittest.skipIf(os.name == "nt", "POSIX permission bits are not enforced on Windows")
    def test_real_file_modes_through_load_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(f'token = "{TOKEN}"\n', encoding="utf-8")

            os.chmod(path, 0o600)
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                config = load_config(path)
            self.assertEqual(config.token, TOKEN)
            self.assertEqual(
                [
                    str(item.message)
                    for item in caught
                    if issubclass(item.category, UserWarning)
                ],
                [],
            )

            os.chmod(path, 0o644)
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                load_config(path)
            messages = [
                str(item.message)
                for item in caught
                if issubclass(item.category, UserWarning)
            ]
            self.assertEqual(len(messages), 1)
            self.assertIn("world-readable", messages[0])


class TestPatternValidation(unittest.TestCase):
    """Invalid rules are skipped one at a time; warnings name rule and field."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.config_file = self.root / "config.toml"

    def _write(self, text: str) -> Path:
        self.config_file.write_text(text, encoding="utf-8")
        return self.config_file

    def _load_with_extra_rule(self, fields: dict[str, object]) -> Config:
        text = (
            f'token = "{TOKEN}"\n\n'
            + _toml_rule(fields)
            + "\n"
            + _toml_rule(VALID_RULE_FIELDS)
        )
        return load_config(self._write(text))

    def test_each_invalid_field_skips_only_that_rule(self) -> None:
        def without(field: str) -> dict[str, object]:
            fields = _broken_rule_fields()
            del fields[field]
            return fields

        cases: list[tuple[str, dict[str, object], str, str]] = [
            ("missing name", without("name"), "name", "patterns[0]"),
            ("missing language", without("language"), "language", "pattern 'Broken rule'"),
            (
                "missing start_pattern",
                without("start_pattern"),
                "start_pattern",
                "pattern 'Broken rule'",
            ),
            (
                "missing message_pattern",
                without("message_pattern"),
                "message_pattern",
                "pattern 'Broken rule'",
            ),
            ("name wrong type", _broken_rule_fields(name=123), "name", "patterns[0]"),
            ("name empty", _broken_rule_fields(name=""), "name", "patterns[0]"),
            (
                "language wrong type",
                _broken_rule_fields(language=5),
                "language",
                "pattern 'Broken rule'",
            ),
            (
                "language empty",
                _broken_rule_fields(language=""),
                "language",
                "pattern 'Broken rule'",
            ),
            (
                "start_pattern wrong type",
                _broken_rule_fields(start_pattern=123),
                "start_pattern",
                "pattern 'Broken rule'",
            ),
            (
                "start_pattern empty",
                _broken_rule_fields(start_pattern=""),
                "start_pattern",
                "pattern 'Broken rule'",
            ),
            (
                "start_pattern invalid regex",
                _broken_rule_fields(start_pattern="("),
                "start_pattern",
                "pattern 'Broken rule'",
            ),
            (
                "message_pattern wrong type",
                _broken_rule_fields(message_pattern=42),
                "message_pattern",
                "pattern 'Broken rule'",
            ),
            (
                "message_pattern empty",
                _broken_rule_fields(message_pattern=""),
                "message_pattern",
                "pattern 'Broken rule'",
            ),
            (
                "message_pattern invalid regex",
                _broken_rule_fields(message_pattern="("),
                "message_pattern",
                "pattern 'Broken rule'",
            ),
            (
                "message_pattern without capture group",
                _broken_rule_fields(message_pattern=r"^BROKEN:\s*.+$"),
                "message_pattern",
                "pattern 'Broken rule'",
            ),
            (
                "location_pattern wrong type",
                _broken_rule_fields(location_pattern=7),
                "location_pattern",
                "pattern 'Broken rule'",
            ),
            (
                "location_pattern invalid regex",
                _broken_rule_fields(location_pattern="("),
                "location_pattern",
                "pattern 'Broken rule'",
            ),
            (
                "location_pattern too many groups",
                _broken_rule_fields(location_pattern=r"(.+):(\d+):(\d+):(\d+)"),
                "location_pattern",
                "pattern 'Broken rule'",
            ),
            (
                "end_condition invalid enum",
                _broken_rule_fields(end_condition="sometimes"),
                "end_condition",
                "pattern 'Broken rule'",
            ),
            (
                "end_condition wrong type",
                _broken_rule_fields(end_condition=5),
                "end_condition",
                "pattern 'Broken rule'",
            ),
            (
                "location_select invalid enum",
                _broken_rule_fields(location_select="middle"),
                "location_select",
                "pattern 'Broken rule'",
            ),
            (
                "location_select wrong type",
                _broken_rule_fields(location_select=True),
                "location_select",
                "pattern 'Broken rule'",
            ),
            (
                "block_size zero",
                _broken_rule_fields(block_size=0),
                "block_size",
                "pattern 'Broken rule'",
            ),
            (
                "block_size negative",
                _broken_rule_fields(block_size=-1),
                "block_size",
                "pattern 'Broken rule'",
            ),
            (
                "block_size bool",
                _broken_rule_fields(block_size=True),
                "block_size",
                "pattern 'Broken rule'",
            ),
            (
                "block_size string",
                _broken_rule_fields(block_size="2"),
                "block_size",
                "pattern 'Broken rule'",
            ),
            (
                "end_pattern invalid regex",
                _broken_rule_fields(end_pattern="("),
                "end_pattern",
                "pattern 'Broken rule'",
            ),
            (
                "end_pattern wrong type",
                _broken_rule_fields(end_pattern=7),
                "end_pattern",
                "pattern 'Broken rule'",
            ),
            (
                "context_pattern invalid regex",
                _broken_rule_fields(context_pattern="("),
                "context_pattern",
                "pattern 'Broken rule'",
            ),
            (
                "context_pattern wrong type",
                _broken_rule_fields(context_pattern=7),
                "context_pattern",
                "pattern 'Broken rule'",
            ),
        ]
        for case_name, fields, field, label in cases:
            with self.subTest(case=case_name):
                config = self._load_with_extra_rule(fields)
                self.assertEqual(config.token, TOKEN)
                self.assertEqual(
                    [p.name for p in config.patterns],
                    ["Valid internal rule"],
                )
                # One warning per broken rule: no duplicated messages.
                self.assertEqual(len(config.warnings), 1, config.warnings)
                warning = config.warnings[0]
                self.assertIn(f"field '{field}'", warning)
                self.assertIn(label, warning)
                self.assertIn("rule skipped", warning)

    def test_regex_resource_limits(self) -> None:
        cases: list[tuple[str, dict[str, object], str, str]] = [
            (
                "regex too long",
                _broken_rule_fields(start_pattern="a" * (MAX_REGEX_LENGTH + 1)),
                "start_pattern",
                "500-character regex limit",
            ),
            (
                "nested quantifier",
                _broken_rule_fields(start_pattern="(a+)+$"),
                "start_pattern",
                "catastrophic backtracking",
            ),
            (
                "ambiguous alternation quantifier",
                _broken_rule_fields(start_pattern="(a|aa)+$"),
                "start_pattern",
                "catastrophic backtracking",
            ),
            (
                "nested star quantifier",
                _broken_rule_fields(message_pattern="(a*)*"),
                "message_pattern",
                "catastrophic backtracking",
            ),
            (
                "huge bounded repeat",
                _broken_rule_fields(start_pattern="a{10001}"),
                "start_pattern",
                "10000 repetition limit",
            ),
            (
                "huge range repeat",
                _broken_rule_fields(location_pattern=r"a{1,10001}"),
                "location_pattern",
                "10000 repetition limit",
            ),
        ]
        for case_name, fields, field, needle in cases:
            with self.subTest(case=case_name):
                config = self._load_with_extra_rule(fields)
                self.assertEqual(config.token, TOKEN)
                self.assertEqual(
                    [p.name for p in config.patterns],
                    ["Valid internal rule"],
                )
                self.assertEqual(len(config.warnings), 1, config.warnings)
                warning = config.warnings[0]
                self.assertIn(f"field '{field}'", warning)
                self.assertIn(needle, warning)
                self.assertIn("pattern 'Broken rule'", warning)

    def test_resource_limit_boundaries_are_accepted(self) -> None:
        cases = [
            ("max regex length", _broken_rule_fields(start_pattern="a" * MAX_REGEX_LENGTH)),
            ("max repeat count", _broken_rule_fields(start_pattern="a{10000}")),
        ]
        for case_name, fields in cases:
            with self.subTest(case=case_name):
                config = self._load_with_extra_rule(fields)
                self.assertEqual(config.token, TOKEN)
                self.assertEqual(
                    [p.name for p in config.patterns],
                    ["Broken rule", "Valid internal rule"],
                )
                self.assertEqual(config.warnings, [])

    def test_pattern_count_limit_is_inclusive_and_truncates_above(self) -> None:
        def build(count: int) -> str:
            rules = []
            for index in range(count):
                fields = dict(VALID_RULE_FIELDS)
                fields["name"] = f"Rule {index}"
                rules.append(_toml_rule(fields))
            return f'token = "{TOKEN}"\n\n' + "\n".join(rules)

        at_limit = load_config(self._write(build(MAX_USER_PATTERNS)))
        self.assertEqual(len(at_limit.patterns), MAX_USER_PATTERNS)
        self.assertEqual(at_limit.warnings, [])

        over = load_config(self._write(build(MAX_USER_PATTERNS + 1)))
        self.assertEqual(len(over.patterns), MAX_USER_PATTERNS)
        self.assertEqual(over.token, TOKEN)
        self.assertEqual(over.patterns[-1].name, f"Rule {MAX_USER_PATTERNS - 1}")
        self.assertEqual(len(over.warnings), 1)
        self.assertIn(
            f"Too many user patterns ({MAX_USER_PATTERNS + 1})",
            over.warnings[0],
        )
        self.assertIn(f"first {MAX_USER_PATTERNS}", over.warnings[0])

    def test_patterns_must_be_array(self) -> None:
        text = f'token = "{TOKEN}"\npatterns = "not-an-array"\n'
        config = load_config(self._write(text))
        self.assertEqual(config.token, TOKEN)
        self.assertEqual(config.patterns, [])
        self.assertEqual(len(config.warnings), 1)
        self.assertIn("field 'patterns'", config.warnings[0])
        self.assertIn("array of tables", config.warnings[0])

    def test_pattern_entry_must_be_table(self) -> None:
        text = f'token = "{TOKEN}"\npatterns = ["not-a-table"]\n'
        config = load_config(self._write(text))
        self.assertEqual(config.token, TOKEN)
        self.assertEqual(config.patterns, [])
        self.assertEqual(len(config.warnings), 1)
        self.assertIn("patterns[0]", config.warnings[0])
        self.assertIn("must be a table", config.warnings[0])


class TestResolveTokenWithConfig(unittest.TestCase):
    """resolve_token priority still works when reading real config files."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _write_config(self, text: str) -> Path:
        path = self.root / "ci-context" / "config.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_cli_token_beats_config_file(self) -> None:
        self._write_config(f'token = "{TOKEN}"\n')
        with patch.dict(os.environ, _config_env(self.root)):
            self.assertEqual(resolve_token("cli-token"), "cli-token")

    def test_config_token_beats_gh(self) -> None:
        self._write_config(f'token = "{TOKEN}"\n')
        with (
            patch.dict(os.environ, _config_env(self.root)),
            patch(
                "ci_context.github.auth._gh_available", return_value=True
            ) as gh_available,
            patch("ci_context.github.auth.subprocess.run") as run,
        ):
            self.assertEqual(resolve_token(None), TOKEN)
        gh_available.assert_not_called()
        run.assert_not_called()

    def test_gh_used_when_no_config_file(self) -> None:
        mock_result = MagicMock()
        mock_result.stdout = "gh-cli-token\n"
        with (
            patch.dict(os.environ, _config_env(self.root)),
            patch("ci_context.github.auth._gh_available", return_value=True),
            patch(
                "ci_context.github.auth.subprocess.run",
                return_value=mock_result,
            ) as run,
        ):
            self.assertEqual(resolve_token(None), "gh-cli-token")
        self.assertEqual(run.call_args[0][0], ["gh", "auth", "token"])

    def test_invalid_pattern_warning_does_not_block_token(self) -> None:
        text = (
            f'token = "{TOKEN}"\n\n'
            + _toml_rule(_broken_rule_fields(message_pattern="no-group"))
            + "\n"
            + _toml_rule(VALID_RULE_FIELDS)
        )
        self._write_config(text)
        with (
            patch.dict(os.environ, _config_env(self.root)),
            patch(
                "ci_context.github.auth._gh_available", return_value=True
            ) as gh_available,
            patch("ci_context.github.auth.subprocess.run") as run,
        ):
            self.assertEqual(resolve_token(None), TOKEN)
        gh_available.assert_not_called()
        run.assert_not_called()

    def test_malformed_config_falls_back_to_gh(self) -> None:
        self._write_config('token = "unterminated\n')
        mock_result = MagicMock()
        mock_result.stdout = "gh-fallback-token"
        with (
            patch.dict(os.environ, _config_env(self.root)),
            patch("ci_context.github.auth._gh_available", return_value=True),
            patch(
                "ci_context.github.auth.subprocess.run",
                return_value=mock_result,
            ),
        ):
            self.assertEqual(resolve_token(None), "gh-fallback-token")


if __name__ == "__main__":
    unittest.main()
