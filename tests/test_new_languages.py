"""Tests for the built-in Rust, C#, Ruby and PHP error patterns.

Each language has positive cases from its fixture (explicit language filter
and automatic detection) and negative cases proving the new patterns do not
steal Python/Node/Go/Java errors. C# and Java stacks stay isolated in
automatic mode.
"""

from __future__ import annotations

import pathlib
import unittest

from ci_context.analysis.extractor import extract_errors
from ci_context.analysis.patterns import get_languages, get_patterns

FIXTURES_DIR = pathlib.Path(__file__).parent / "fixtures"

NEW_ERROR_TYPES = {
    "Rust panic",
    "Rust panic (legacy)",
    "Rust compiler error",
    "Rust test failure",
    "C# exception",
    "C# compiler error",
    "Ruby exception",
    "Ruby backtrace",
    "PHP error",
}


def _load_fixture(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


def _summary(errors: list) -> list[tuple[str, str, str | None, str]]:
    return [
        (error.error_type, error.message, error.file_location, error.confidence)
        for error in errors
    ]


class TestRustPatterns(unittest.TestCase):
    """Rust panics (current and legacy), rustc diagnostics, cargo failures."""

    def test_rust_fixture_explicit_and_automatic_extraction(self) -> None:
        log = _load_fixture("rust_errors.log")
        for language in ("rust", None):
            with self.subTest(language=language):
                errors = extract_errors(log, language=language)
                self.assertEqual(
                    {e.error_type for e in errors},
                    {
                        "Rust panic",
                        "Rust panic (legacy)",
                        "Rust compiler error",
                        "Rust test failure",
                    },
                )

                current = [e for e in errors if e.error_type == "Rust panic"]
                self.assertEqual(len(current), 1)
                self.assertEqual(current[0].message, "attempt to divide by zero")
                self.assertEqual(current[0].file_location, "src/lib.rs:42")
                self.assertEqual(current[0].confidence, "high")

                legacy = [e for e in errors if e.error_type == "Rust panic (legacy)"]
                self.assertEqual(len(legacy), 1)
                self.assertIn("index out of bounds", legacy[0].message)
                self.assertEqual(legacy[0].file_location, "src/old.rs:10")
                self.assertEqual(legacy[0].confidence, "high")

                compiler = [e for e in errors if e.error_type == "Rust compiler error"]
                unresolved = [e for e in compiler if "cannot find value" in e.message]
                self.assertEqual(len(unresolved), 1)
                self.assertEqual(
                    unresolved[0].message,
                    "cannot find value `missing` in this scope",
                )
                self.assertEqual(unresolved[0].file_location, "src/main.rs:12")
                self.assertEqual(unresolved[0].confidence, "high")
                summary = [e for e in compiler if "could not compile" in e.message]
                self.assertEqual(len(summary), 1)
                self.assertIsNone(summary[0].file_location)
                self.assertEqual(summary[0].confidence, "medium")

                test_failure = [e for e in errors if e.error_type == "Rust test failure"]
                self.assertEqual(len(test_failure), 1)
                self.assertIn("test_panic_current ... FAILED", test_failure[0].message)
                self.assertIsNone(test_failure[0].file_location)
                self.assertEqual(test_failure[0].confidence, "medium")

    def test_rust_patterns_do_not_claim_other_language_logs(self) -> None:
        fixtures = (
            "python_traceback.log",
            "node_errors.log",
            "go_errors.log",
            "java_errors.log",
            "csharp_errors.log",
            "ruby_errors.log",
            "php_errors.log",
        )
        for fixture in fixtures:
            with self.subTest(fixture=fixture):
                errors = extract_errors(_load_fixture(fixture), language="rust")
                self.assertEqual(errors, [])


class TestCSharpPatterns(unittest.TestCase):
    """C# exceptions and MSBuild/Roslyn compiler diagnostics."""

    def test_csharp_fixture_explicit_and_automatic_extraction(self) -> None:
        log = _load_fixture("csharp_errors.log")
        for language in ("csharp", None):
            with self.subTest(language=language):
                errors = extract_errors(log, language=language)
                self.assertEqual(
                    {e.error_type for e in errors},
                    {"C# exception", "C# compiler error"},
                )

                compiler = [e for e in errors if e.error_type == "C# compiler error"]
                self.assertEqual(len(compiler), 2)
                cs0103 = [e for e in compiler if "CS0103" in e.message]
                self.assertEqual(len(cs0103), 1)
                self.assertEqual(
                    cs0103[0].message,
                    "CS0103: The name 'missing' does not exist in the current context",
                )
                self.assertEqual(cs0103[0].file_location, "Program.cs:12")
                self.assertEqual(cs0103[0].confidence, "high")
                cs1002 = [e for e in compiler if "CS1002" in e.message]
                self.assertEqual(len(cs1002), 1)
                self.assertEqual(cs1002[0].file_location, "Program.cs:20")
                self.assertEqual(cs1002[0].confidence, "high")

                exceptions = [e for e in errors if e.error_type == "C# exception"]
                self.assertEqual(len(exceptions), 2)
                null_ref = [e for e in exceptions if "NullReferenceException" in e.message]
                self.assertEqual(len(null_ref), 1)
                self.assertEqual(
                    null_ref[0].message,
                    "System.NullReferenceException: "
                    "Object reference not set to an instance of an object",
                )
                self.assertEqual(
                    null_ref[0].file_location,
                    "/home/runner/work/app/Program.cs:17",
                )
                self.assertEqual(null_ref[0].confidence, "high")
                invalid_op = [
                    e for e in exceptions if "InvalidOperationException" in e.message
                ]
                self.assertEqual(len(invalid_op), 1)
                self.assertEqual(
                    invalid_op[0].message,
                    "System.InvalidOperationException: Sequence contains no elements",
                )
                self.assertEqual(
                    invalid_op[0].file_location,
                    "/home/runner/work/app/Program.cs:42",
                )
                self.assertEqual(invalid_op[0].confidence, "high")

    def test_csharp_exception_needs_csharp_evidence_in_automatic_mode(self) -> None:
        bare_system = "System.InvalidOperationException: Sequence contains no elements\n"
        self.assertEqual(extract_errors(bare_system), [])

        # Java's package-qualified exception still belongs to Java, not C#.
        java_exception = "com.example.ServiceException: boom\n"
        errors = extract_errors(java_exception)
        self.assertEqual([e.error_type for e in errors], ["Java Exception"])
        self.assertEqual(errors[0].message, "com.example.ServiceException: boom")
        self.assertIsNone(errors[0].file_location)
        self.assertEqual(errors[0].confidence, "medium")

    def test_csharp_does_not_claim_go_ruby_php_or_node_fixtures(self) -> None:
        fixtures = (
            "node_errors.log",
            "go_errors.log",
            "rust_errors.log",
            "ruby_errors.log",
            "php_errors.log",
        )
        for fixture in fixtures:
            with self.subTest(fixture=fixture):
                errors = extract_errors(_load_fixture(fixture), language="csharp")
                self.assertEqual(errors, [])


class TestRubyPatterns(unittest.TestCase):
    """Ruby exception lines and Ruby backtraces (including the Python guard)."""

    def test_ruby_fixture_explicit_and_automatic_extraction(self) -> None:
        log = _load_fixture("ruby_errors.log")
        for language in ("ruby", None):
            with self.subTest(language=language):
                errors = extract_errors(log, language=language)
                self.assertEqual(
                    {e.error_type for e in errors},
                    {"Ruby exception", "Ruby backtrace"},
                )

                backtraces = [e for e in errors if e.error_type == "Ruby backtrace"]
                self.assertEqual(len(backtraces), 1)
                backtrace = backtraces[0]
                self.assertIn("divided by zero", backtrace.message)
                self.assertNotIn("ZeroDivisionError", backtrace.message)
                self.assertEqual(backtrace.file_location, "app.rb:10")
                self.assertEqual(backtrace.confidence, "high")

                exceptions = [e for e in errors if e.error_type == "Ruby exception"]
                self.assertEqual(len(exceptions), 2)
                no_method = [
                    e for e in exceptions if "undefined method" in e.message
                ]
                self.assertEqual(len(no_method), 1)
                self.assertEqual(no_method[0].message, "undefined method `name' for nil")
                self.assertEqual(no_method[0].file_location, "app.rb:15")
                self.assertEqual(no_method[0].confidence, "high")
                load_error = [
                    e for e in exceptions if "cannot load such file" in e.message
                ]
                self.assertEqual(len(load_error), 1)
                self.assertEqual(load_error[0].message, "cannot load such file -- missing")
                self.assertEqual(load_error[0].file_location, "config.rb:7")
                self.assertEqual(load_error[0].confidence, "high")

                # The final .rb line inside the backtrace must not become a
                # second Ruby exception entry.
                self.assertFalse(
                    any(
                        e.error_type == "Ruby exception" and e.file_location == "app.rb:10"
                        for e in errors
                    )
                )

    def test_ruby_does_not_steal_python_traceback(self) -> None:
        log = _load_fixture("python_traceback.log")
        errors = extract_errors(log)
        types = {e.error_type for e in errors}
        self.assertIn("Python Traceback", types)
        self.assertNotIn("Ruby backtrace", types)
        self.assertNotIn("Ruby exception", types)

        tracebacks = [e for e in errors if e.error_type == "Python Traceback"]
        self.assertTrue(tracebacks)
        self.assertIn("invalid literal for int()", tracebacks[0].message)
        self.assertEqual(tracebacks[0].file_location, "src/parser.py:42")
        self.assertEqual(tracebacks[0].confidence, "high")

    def test_ruby_filter_does_not_claim_non_ruby_fixtures(self) -> None:
        fixtures = (
            "node_errors.log",
            "go_errors.log",
            "java_errors.log",
            "rust_errors.log",
            "csharp_errors.log",
            "php_errors.log",
        )
        for fixture in fixtures:
            with self.subTest(fixture=fixture):
                errors = extract_errors(_load_fixture(fixture), language="ruby")
                self.assertEqual(errors, [])


class TestPhpPatterns(unittest.TestCase):
    """PHP fatal and parse diagnostics."""

    def test_php_fixture_explicit_and_automatic_extraction(self) -> None:
        log = _load_fixture("php_errors.log")
        for language in ("php", None):
            with self.subTest(language=language):
                errors = extract_errors(log, language=language)
                self.assertEqual(len(errors), 2)
                self.assertEqual({e.error_type for e in errors}, {"PHP error"})

                fatal = [
                    e for e in errors if "Call to undefined function" in e.message
                ]
                self.assertEqual(len(fatal), 1)
                self.assertEqual(
                    fatal[0].message,
                    "Uncaught Error: Call to undefined function "
                    "missing_function() in /var/www/html/index.php:10",
                )
                self.assertEqual(fatal[0].file_location, "/var/www/html/index.php:10")
                self.assertEqual(fatal[0].confidence, "high")

                parse = [e for e in errors if "syntax error" in e.message]
                self.assertEqual(len(parse), 1)
                self.assertEqual(
                    parse[0].message,
                    'syntax error, unexpected token "}" in '
                    "/var/www/html/app.php on line 42",
                )
                self.assertEqual(parse[0].file_location, "/var/www/html/app.php:42")
                self.assertEqual(parse[0].confidence, "high")

    def test_uncaught_js_error_is_not_claimed_by_php_or_ruby(self) -> None:
        log = (
            "Uncaught Error: Cannot find module './utils'\n"
            "    at Object.<anonymous> (/app/src/index.js:10:25)\n"
        )
        errors = extract_errors(log)
        self.assertEqual(
            [(e.error_type, e.message, e.file_location, e.confidence) for e in errors],
            [("Error + stack (Node.js)", "Cannot find module './utils'",
              "/app/src/index.js:10", "high")],
        )
        for language in ("php", "ruby"):
            with self.subTest(language=language):
                self.assertEqual(extract_errors(log, language=language), [])

    def test_php_filter_does_not_claim_other_fixtures(self) -> None:
        fixtures = (
            "python_traceback.log",
            "node_errors.log",
            "go_errors.log",
            "java_errors.log",
            "rust_errors.log",
            "csharp_errors.log",
            "ruby_errors.log",
        )
        for fixture in fixtures:
            with self.subTest(fixture=fixture):
                errors = extract_errors(_load_fixture(fixture), language="php")
                self.assertEqual(errors, [])


class TestCrossLanguageIsolation(unittest.TestCase):
    """New built-ins must not regress or steal existing language results."""

    def test_new_languages_are_registered(self) -> None:
        languages = get_languages()
        for language in ("rust", "csharp", "ruby", "php"):
            self.assertIn(language, languages)
            self.assertTrue(get_patterns(language))

    def test_existing_fixtures_match_own_language_filter(self) -> None:
        cases = {
            "python_traceback.log": "python",
            "node_errors.log": "node",
            "go_errors.log": "go",
            "java_errors.log": "java",
        }
        for fixture, language in cases.items():
            with self.subTest(fixture=fixture):
                log = _load_fixture(fixture)
                default = _summary(extract_errors(log))
                filtered = _summary(extract_errors(log, language=language))
                self.assertEqual(default, filtered)
                self.assertFalse(
                    {entry[0] for entry in default} & NEW_ERROR_TYPES,
                    f"{fixture} was claimed by a new built-in: {default}",
                )

    def test_new_fixtures_match_own_language_filter(self) -> None:
        cases = {
            "rust_errors.log": "rust",
            "csharp_errors.log": "csharp",
            "ruby_errors.log": "ruby",
            "php_errors.log": "php",
        }
        for fixture, language in cases.items():
            with self.subTest(fixture=fixture):
                log = _load_fixture(fixture)
                default = _summary(extract_errors(log))
                filtered = _summary(extract_errors(log, language=language))
                self.assertEqual(default, filtered)
                self.assertTrue({entry[0] for entry in default})
                self.assertFalse(
                    {entry[0] for entry in default}
                    - {
                        "Rust panic",
                        "Rust panic (legacy)",
                        "Rust compiler error",
                        "Rust test failure",
                        "C# exception",
                        "C# compiler error",
                        "Ruby exception",
                        "Ruby backtrace",
                        "PHP error",
                    }
                )

    def test_csharp_and_java_stay_isolated_in_automatic_mode(self) -> None:
        csharp_types = {
            e.error_type for e in extract_errors(_load_fixture("csharp_errors.log"))
        }
        java_types = {
            e.error_type for e in extract_errors(_load_fixture("java_errors.log"))
        }
        self.assertNotIn("Java Exception", csharp_types)
        self.assertNotIn("Java compilation error", csharp_types)
        self.assertNotIn("C# exception", java_types)
        self.assertNotIn("C# compiler error", java_types)

        # Compiler diagnostics have distinct file suffixes even when the
        # caller explicitly asks for the other language.
        csharp_compile = "Program.cs(12,5): error CS0103: The name 'x' does not exist\n"
        self.assertEqual(extract_errors(csharp_compile, language="java"), [])
        java_compile = "App.java:10: error: cannot find symbol\n"
        self.assertEqual(extract_errors(java_compile, language="csharp"), [])

    def test_new_language_fixtures_reject_unrelated_explicit_filters(self) -> None:
        filters = {
            "rust_errors.log": ("python", "node", "go", "java"),
            "csharp_errors.log": ("python", "go", "ruby", "php", "rust"),
            "ruby_errors.log": ("node", "go", "java", "php", "rust"),
            "php_errors.log": ("python", "node", "go", "java", "rust", "ruby", "csharp"),
        }
        for fixture, languages in filters.items():
            log = _load_fixture(fixture)
            for language in languages:
                with self.subTest(fixture=fixture, language=language):
                    self.assertEqual(extract_errors(log, language=language), [])

    def test_go_panic_and_jest_fail_are_not_stolen(self) -> None:
        go_log = "panic: runtime error: index out of range\n"
        go_errors = extract_errors(go_log)
        self.assertEqual([e.error_type for e in go_errors], ["Go panic"])
        self.assertEqual(go_errors[0].message, "runtime error: index out of range")
        self.assertIsNone(go_errors[0].file_location)

        jest_log = "FAIL src/__tests__/api.test.js\n"
        jest_errors = extract_errors(jest_log)
        self.assertEqual([e.error_type for e in jest_errors], ["Jest FAIL"])
        self.assertEqual(jest_errors[0].file_location, "src/__tests__/api.test.js")


if __name__ == "__main__":
    unittest.main()
