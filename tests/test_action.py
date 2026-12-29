"""Tests for the composite action and example workflow (text assertions only)."""

import re
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_ACTION = _ROOT / "action.yml"
_EXAMPLE = _ROOT / "examples" / "ci-context-report.yml"


def _strip_comments(text: str) -> str:
    """Return only non-comment lines so comments cannot satisfy assertions."""
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )


def _action_inputs(text: str) -> dict[str, str]:
    """Parse the top-level inputs block into {name: raw body} without PyYAML."""
    match = re.search(r"(?ms)^inputs:\n(.*?)^runs:\n", text)
    if match is None:
        raise AssertionError("action.yml has no top-level inputs block")
    inputs: dict[str, str] = {}
    current: str | None = None
    chunks: list[str] = []
    for line in match.group(1).splitlines():
        name_match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
        if name_match:
            if current is not None:
                inputs[current] = "\n".join(chunks)
            current = name_match.group(1)
            chunks = []
        elif current is not None:
            chunks.append(line)
    if current is not None:
        inputs[current] = "\n".join(chunks)
    return inputs


def _run_scripts(text: str) -> list[str]:
    """Extract every `run: |` script body for security/behavior assertions."""
    lines = text.splitlines()
    scripts: list[str] = []
    index = 0
    while index < len(lines):
        match = re.match(r"^(\s*)run:\s*\|\s*$", lines[index])
        if match is None:
            index += 1
            continue
        base_indent = len(match.group(1))
        index += 1
        block: list[str] = []
        while index < len(lines):
            line = lines[index]
            if line.strip() and len(line) - len(line.lstrip()) <= base_indent:
                break
            block.append(line)
            index += 1
        scripts.append("\n".join(block))
    return scripts


def _step_block(text: str, needle: str) -> str:
    """Return the YAML list-item step containing needle (comments excluded)."""
    lines = text.splitlines()
    index = next(
        i
        for i, line in enumerate(lines)
        if needle in line and not line.lstrip().startswith("#")
    )
    start = index
    while start > 0 and not re.match(r"^\s*-\s+\S", lines[start]):
        start -= 1
    end = index + 1
    while end < len(lines) and not re.match(r"^\s*-\s+\S", lines[end]):
        end += 1
    return "\n".join(lines[start:end])


def _permission_scopes(code: str) -> dict[str, str]:
    """Parse the multiline top-level permissions mapping from comment-free YAML."""
    match = re.search(r"(?ms)^permissions:\n((?:  [^\n]+\n?)+)", code)
    if match is None:
        raise AssertionError("no top-level permissions mapping found")
    return dict(re.findall(r"(?m)^  ([a-z-]+):\s*(\S+)$", match.group(1)))


class TestCompositeAction(unittest.TestCase):
    """Verify action.yml is a safe composite action writing the Step Summary."""

    def setUp(self):
        self.text = _ACTION.read_text(encoding="utf-8")
        self.code = _strip_comments(self.text)

    def test_action_and_example_files_exist(self):
        self.assertTrue(_ACTION.is_file(), f"missing {_ACTION}")
        self.assertTrue(_EXAMPLE.is_file(), f"missing {_EXAMPLE}")

    def test_is_a_composite_action(self):
        self.assertRegex(self.text, r"(?m)^runs:\s*$")
        runs_block = self.text.split("\nruns:\n", 1)[1]
        self.assertRegex(runs_block, r"(?m)^\s+using:\s*composite\s*$")
        self.assertNotRegex(self.text, r"(?m)^\s+using:\s*(node|docker)\s*$")

    def test_declares_run_id_token_and_repo_inputs(self):
        inputs = _action_inputs(self.text)
        self.assertTrue({"run-id", "github-token", "repo"} <= set(inputs))
        self.assertIn("required: true", inputs["run-id"])
        self.assertIn("required: true", inputs["github-token"])
        self.assertIn("required: false", inputs["repo"])
        # The token must arrive through the workflow secret, never a default.
        self.assertNotIn("default:", inputs["github-token"])

    def test_marketplace_description_is_under_the_limit(self):
        # The Marketplace release form rejects descriptions of 125+ characters
        # and expects the top-level description to read as one sentence.
        match = re.search(r"(?ms)^description:\s*>-\s*\n((?:[ \t]+[^\n]*\n?)+)", self.text)
        self.assertIsNotNone(match, "action.yml has no folded description")
        assert match is not None
        description = " ".join(match.group(1).split())
        self.assertLess(len(description), 125)
        self.assertNotIn("\n", description)

    def test_marketplace_branding_is_declared(self):
        # Marketplace validates the icon against Feather v4.28 and the color
        # against a fixed set; both are required before the release form lets
        # the action be published.
        match = re.search(
            r"(?ms)^branding:\s*\n  icon:\s*([a-z0-9-]+)\s*\n  color:\s*([a-z-]+)\s*$",
            self.code,
        )
        self.assertIsNotNone(match, "action.yml has no complete branding block")
        assert match is not None
        icon, color = match.groups()
        self.assertEqual(icon, "file-text")
        self.assertIn(
            color,
            {"white", "yellow", "blue", "green", "orange", "red", "purple", "gray-dark"},
        )

    def test_runtime_writes_markdown_to_step_summary(self):
        scripts = _run_scripts(self.code)
        self.assertTrue(scripts, "action.yml has no run script")
        script = next(s for s in scripts if "GITHUB_STEP_SUMMARY" in s)
        self.assertIn('>> "$GITHUB_STEP_SUMMARY"', script)
        self.assertIn('--token "$GITHUB_TOKEN"', script)
        self.assertIn("--markdown", script)
        self.assertIn("--force", script)
        self.assertRegex(script, r"\bgh run\b")
        self.assertRegex(script, r"\bci-context\b")
        self.assertIn("$GITHUB_ACTION_PATH", script)
        self.assertIn("GITHUB_REPOSITORY", script)

    def test_token_is_passed_through_env_only(self):
        self.assertIn("GITHUB_TOKEN: ${{ inputs.github-token }}", self.code)
        script = next(s for s in _run_scripts(self.code) if "ci-context" in s)
        self.assertNotIn("inputs.github-token", script)
        self.assertNotIn("secrets.", script)
        self.assertNotRegex(script, r"(?im)\becho\b.*token")
        self.assertNotIn("::add-mask::", script)

    def test_analysis_failure_is_not_swallowed(self):
        script = next(s for s in _run_scripts(self.code) if "ci-context" in s)
        self.assertIn("set -euo pipefail", script)
        for forbidden in ("|| true", "|| :", "exit 0", "continue-on-error", "set -x"):
            self.assertNotIn(forbidden, script)
        self.assertNotIn("continue-on-error", self.code)

    def test_usage_documents_failure_condition_and_minimal_permissions(self):
        for expected in (
            "if: failure()",
            "contents: read",
            "actions: read",
            "pull-requests: read",
            "pull-requests: write",
        ):
            self.assertIn(expected, self.text)
        self.assertNotIn("write-all", self.text)


class TestExampleWorkflow(unittest.TestCase):
    """Verify the example runs only on failure and preserves the job outcome."""

    def setUp(self):
        self.text = _EXAMPLE.read_text(encoding="utf-8")
        self.code = _strip_comments(self.text)

    def test_report_job_has_failure_condition_and_step_is_unconditional(self):
        report_job = self.code[self.code.index("  report:") :]
        job_header = report_job.split("steps:", 1)[0]
        self.assertIn("needs: test", job_header)
        self.assertIn("if: failure()", job_header)
        step = _step_block(self.text, "ci-context@v0.4.1")
        # Inside a dedicated failure-only job no earlier step has failed, so a
        # step-level `if: failure()` would evaluate false and skip the report.
        self.assertNotIn("if:", step)
        self.assertRegex(step, r"uses:\s+\S+/ci-context@v0\.4\.1")
        self.assertIn("run-id: ${{ github.run_id }}", step)
        self.assertIn("github-token: ${{ secrets.GITHUB_TOKEN }}", step)
        self.assertIn("repo: ${{ github.repository }}", step)
        self.assertNotIn("continue-on-error", step)

    def test_report_runs_after_a_failing_job_and_does_not_mask_it(self):
        self.assertIn("needs: test", self.code)
        self.assertGreaterEqual(self.code.count("if: failure()"), 1)
        self.assertLess(self.code.index("Run tests"), self.code.index("ci-context@v0.4.1"))
        self.assertNotIn("continue-on-error", self.code)
        self.assertNotIn("always()", self.code)
        for forbidden in ("|| true", "|| :", "exit 0"):
            self.assertNotIn(forbidden, self.code)

    def test_permissions_are_minimal_read_only(self):
        self.assertEqual(
            _permission_scopes(self.code),
            {
                "contents": "read",
                "actions": "read",
                "pull-requests": "read",
            },
        )
        self.assertNotIn("write-all", self.code)
        self.assertNotIn(": write", self.code)

    def test_no_token_is_echoed(self):
        for script in _run_scripts(self.code):
            self.assertNotIn("TOKEN", script)
            self.assertNotRegex(script, r"(?im)\becho\b")
        self.assertNotIn("::add-mask::", self.code)


if __name__ == "__main__":
    unittest.main()
