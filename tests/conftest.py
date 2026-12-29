"""Shared test fixtures and configuration."""

from __future__ import annotations

import os

import pytest


@pytest.fixture(autouse=True)
def _isolate_cache_per_test(tmp_path, monkeypatch):
    """Keep run-metadata caching from leaking state across test cases."""
    if os.name == "nt":
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    else:
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
