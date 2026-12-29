"""Configuration layer — path resolution, token, and user error patterns.

The config file is small TOML shared by authentication and pattern
extensions. Keeping path/permission/validation rules here means ``auth`` and
the CLI read the same file with the same semantics.
"""

from __future__ import annotations

import logging
import os
import re
import stat
import tomllib
import warnings
from dataclasses import dataclass, field
from pathlib import Path

from ci_context.analysis.patterns import ErrorPattern

logger = logging.getLogger(__name__)

# Resource caps: user patterns expand the regex workload, so keep the number
# of rules and the compiled pattern size bounded. Suspicious constructs are
# rejected during validation instead of risking catastrophic backtracking.
MAX_USER_PATTERNS = 50
MAX_REGEX_LENGTH = 500
MAX_REPEAT_COUNT = 10_000

_END_CONDITIONS = {"blank_line", "next_start", "eof", "fixed_lines"}
_LOCATION_SELECTS = {"first", "last"}
_REGEX_FIELDS = (
    "start_pattern",
    "message_pattern",
    "location_pattern",
    "end_pattern",
    "context_pattern",
)


@dataclass
class Config:
    """Parsed config file contents plus non-fatal validation warnings."""

    token: str | None = None
    patterns: list[ErrorPattern] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    path: Path | None = None


def config_path() -> Path:
    """Resolve the per-user config file path on Windows and POSIX."""
    if os.name == "nt":
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(appdata) / "ci-context" / "config.toml"
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "ci-context" / "config.toml"


def check_config_permissions(config_file: Path) -> None:
    """Warn when a POSIX config file is readable by other users."""
    if os.name == "nt":
        return
    try:
        mode = config_file.stat().st_mode
        if mode & stat.S_IROTH:
            warnings.warn(
                f"Config file {config_file} is world-readable. "
                f"Run: chmod 600 {config_file}",
                stacklevel=3,
            )
    except OSError:
        # stat() can race with a deleted file; a warning is not worth failure.
        pass


def load_config(path: Path | None = None) -> Config:
    """Load token and user patterns; malformed rules are skipped with warnings.

    A missing config is an empty configuration. A malformed TOML file, an
    unreadable file, or an invalid individual pattern never aborts the CLI:
    each produces a warning and the rest of the config still loads.
    """
    config_file = path if path is not None else config_path()
    result = Config(path=config_file)
    if not config_file.exists():
        return result

    check_config_permissions(config_file)
    try:
        with config_file.open("rb") as handle:
            data = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        result.warnings.append(f"Failed to parse config file {config_file}: {exc}")
        return result
    except OSError as exc:
        result.warnings.append(f"Cannot read config file {config_file}: {exc}")
        return result

    raw_token = data.get("token")
    if isinstance(raw_token, str) and raw_token:
        result.token = raw_token
    elif raw_token is not None:
        result.warnings.append("Config field 'token' must be a non-empty string; ignored.")

    result.patterns, pattern_warnings = _parse_patterns(data.get("patterns", []))
    result.warnings.extend(pattern_warnings)
    return result


def load_user_patterns(path: Path | None = None) -> tuple[list[ErrorPattern], list[str]]:
    """Return validated user patterns and warnings for CLI consumption."""
    config = load_config(path)
    return config.patterns, config.warnings


def _parse_patterns(raw: object) -> tuple[list[ErrorPattern], list[str]]:
    warnings_out: list[str] = []
    if raw is None:
        return [], warnings_out
    if not isinstance(raw, list):
        return [], ["Config field 'patterns' must be an array of tables; ignored."]
    if len(raw) > MAX_USER_PATTERNS:
        warnings_out.append(
            f"Too many user patterns ({len(raw)}); only the first "
            f"{MAX_USER_PATTERNS} are considered."
        )
    patterns: list[ErrorPattern] = []
    for index, entry in enumerate(raw[:MAX_USER_PATTERNS]):
        parsed, entry_warnings = _parse_pattern(entry, index)
        warnings_out.extend(entry_warnings)
        if parsed is not None:
            patterns.append(parsed)
    return patterns, warnings_out


def _parse_pattern(
    entry: object, index: int
) -> tuple[ErrorPattern | None, list[str]]:
    if not isinstance(entry, dict):
        return None, [f"patterns[{index}]: each entry must be a table; skipped."]
    raw_name = entry.get("name")
    label = (
        f"pattern '{raw_name}'"
        if isinstance(raw_name, str) and raw_name.strip()
        else f"patterns[{index}]"
    )
    errors: list[str] = []
    values: dict[str, str] = {}
    invalid_required: set[str] = set()

    for field_name in ("name", "language", "start_pattern", "message_pattern"):
        raw_value = entry.get(field_name)
        if field_name not in entry:
            errors.append(f"{label}: field '{field_name}' is required")
            invalid_required.add(field_name)
        elif not isinstance(raw_value, str) or not raw_value.strip():
            errors.append(f"{label}: field '{field_name}' must be a non-empty string")
            invalid_required.add(field_name)
        else:
            values[field_name] = raw_value.strip()

    if "name" in values:
        label = f"pattern '{values['name']}'"
    if "language" in values:
        values["language"] = values["language"].lower()

    end_condition = entry.get("end_condition", "next_start")
    if not isinstance(end_condition, str) or end_condition not in _END_CONDITIONS:
        errors.append(
            f"{label}: field 'end_condition' must be one of "
            f"{', '.join(sorted(_END_CONDITIONS))}"
        )
    location_select = entry.get("location_select", "first")
    if not isinstance(location_select, str) or location_select not in _LOCATION_SELECTS:
        errors.append(f"{label}: field 'location_select' must be 'first' or 'last'")

    block_size = entry.get("block_size", 1)
    if isinstance(block_size, bool) or not isinstance(block_size, int) or block_size < 1:
        errors.append(f"{label}: field 'block_size' must be an integer >= 1")

    compiled: dict[str, re.Pattern[str]] = {}
    for field_name in _REGEX_FIELDS:
        # Required regex fields already failed the type/emptiness check above;
        # re-checking them here would duplicate the same warning.
        if field_name not in entry or field_name in invalid_required:
            continue
        raw_value = entry[field_name]
        required = field_name in ("start_pattern", "message_pattern")
        if raw_value is None and not required:
            continue
        if not isinstance(raw_value, str) or not raw_value:
            errors.append(f"{label}: field '{field_name}' must be a non-empty string")
            continue
        if len(raw_value) > MAX_REGEX_LENGTH:
            errors.append(
                f"{label}: field '{field_name}' exceeds the "
                f"{MAX_REGEX_LENGTH}-character regex limit"
            )
            continue
        unsafe_reason = _unsafe_regex_reason(raw_value)
        if unsafe_reason is not None:
            errors.append(f"{label}: field '{field_name}' rejected: {unsafe_reason}")
            continue
        try:
            compiled[field_name] = re.compile(raw_value)
        except re.error as exc:
            errors.append(f"{label}: field '{field_name}' has invalid regex: {exc}")

    if "message_pattern" in compiled and compiled["message_pattern"].groups < 1:
        errors.append(
            f"{label}: field 'message_pattern' must contain at least one capturing group"
        )
    if "location_pattern" in compiled and compiled["location_pattern"].groups > 3:
        errors.append(
            f"{label}: field 'location_pattern' must have at most three capturing groups "
            "(file:line or file:line:column)"
        )

    if errors:
        return None, [f"{message}; rule skipped." for message in errors]

    assert "name" in values
    assert "language" in values
    assert "start_pattern" in compiled
    assert "message_pattern" in compiled
    return (
        ErrorPattern(
            name=values["name"],
            language=values["language"],
            start_pattern=compiled["start_pattern"],
            message_pattern=compiled["message_pattern"],
            location_pattern=compiled.get("location_pattern"),
            end_condition=str(entry.get("end_condition", "next_start")),
            block_size=int(block_size),
            end_pattern=compiled.get("end_pattern"),
            context_pattern=compiled.get("context_pattern"),
            location_select="last" if location_select == "last" else "first",
        ),
        [],
    )


def _unsafe_regex_reason(pattern: str) -> str | None:
    """Conservatively reject constructs with exponential backtracking risk.

    This is a static helper (no Python internals): a quantified group that
    itself contains a quantifier or alternation is the classic catastrophic
    shape, and huge bounded repeats can also blow up work/memory.
    """
    for match in re.finditer(r"\{(\d+)(?:,(\d*))?\}", pattern):
        bounds = [int(match.group(1))]
        if match.group(2):
            bounds.append(int(match.group(2)))
        if max(bounds) > MAX_REPEAT_COUNT:
            return (
                f"quantifier bound exceeds the {MAX_REPEAT_COUNT} repetition limit"
            )

    groups: list[dict[str, bool]] = [
        {"has_repeat": False, "has_alternation": False, "last_complex": False}
    ]
    index = 0
    in_class = False
    while index < len(pattern):
        char = pattern[index]
        if char == "\\":
            index += 2
            continue
        if in_class:
            if char == "]":
                in_class = False
            index += 1
            continue
        if char == "[":
            in_class = True
            groups[-1]["last_complex"] = False
            index += 1
            continue
        if char == "(":
            groups.append(
                {"has_repeat": False, "has_alternation": False, "last_complex": False}
            )
            index += 1
            continue
        if char == ")":
            if len(groups) > 1:
                finished = groups.pop()
                complex_group = (
                    finished["has_repeat"]
                    or finished["has_alternation"]
                    or finished["last_complex"]
                )
            else:
                complex_group = False
            groups[-1]["last_complex"] = complex_group
            index += 1
            continue
        if char == "|":
            groups[-1]["has_alternation"] = True
            groups[-1]["last_complex"] = False
            index += 1
            continue
        if char in "*+?" or char == "{":
            if char == "{":
                quant_match = re.match(r"\{\d+(?:,\d*)?\}", pattern[index:])
                if quant_match is None:
                    index += 1
                    continue
                token_length = len(quant_match.group(0))
            else:
                token_length = 1
            if groups[-1]["last_complex"]:
                return "nested or ambiguous quantifier can cause catastrophic backtracking"
            groups[-1]["has_repeat"] = True
            index += token_length
            continue
        if char != "{":
            groups[-1]["last_complex"] = False
        index += 1
    return None


__all__ = [
    "MAX_REGEX_LENGTH",
    "MAX_USER_PATTERNS",
    "Config",
    "check_config_permissions",
    "config_path",
    "load_config",
    "load_user_patterns",
]
