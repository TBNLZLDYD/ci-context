"""Tests for honouring a custom CA bundle without re-enabling proxies."""

from __future__ import annotations

import os
import ssl
import unittest
from unittest.mock import patch

import certifi

from ci_context.github.client import _httpx_verify_context


class TestHttpxVerifyContext(unittest.TestCase):
    def test_default_returns_true(self) -> None:
        with patch.dict(
            os.environ, {"SSL_CERT_FILE": "", "REQUESTS_CA_BUNDLE": ""}
        ):
            self.assertIs(_httpx_verify_context(), True)

    def test_ssl_cert_file_becomes_ssl_context(self) -> None:
        with patch.dict(os.environ, {"SSL_CERT_FILE": certifi.where()}):
            context = _httpx_verify_context()
        self.assertIsInstance(context, ssl.SSLContext)

    def test_requests_ca_bundle_is_used_as_fallback(self) -> None:
        with patch.dict(
            os.environ,
            {"SSL_CERT_FILE": "", "REQUESTS_CA_BUNDLE": certifi.where()},
        ):
            context = _httpx_verify_context()
        self.assertIsInstance(context, ssl.SSLContext)

    def test_missing_bundle_falls_back_to_default_verification(self) -> None:
        missing = os.path.join(os.environ.get("TEMP", "/tmp"), "no-such-ca-bundle.pem")
        with (
            patch.dict(
                os.environ,
                {"SSL_CERT_FILE": missing, "REQUESTS_CA_BUNDLE": ""},
            ),
            self.assertLogs("ci_context.github.client", level="WARNING") as logs,
        ):
            self.assertIs(_httpx_verify_context(), True)
        self.assertIn("Could not load custom CA bundle", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
