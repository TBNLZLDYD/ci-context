"""Authentication — resolve GitHub tokens from config file or gh CLI."""

from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path

from ci_context.config import check_config_permissions, load_config

logger = logging.getLogger(__name__)


def resolve_token(cli_token: str | None = None) -> str:
    """
    Token resolution priority:
    1. cli_token (--token CLI argument)
    2. Config file (~/.config/ci-context/config.toml)
    3. gh auth token command (subprocess)

    Raises:
        AuthError: If no token found (includes tried methods in message)
    """
    tried: list[str] = []

    # 1. CLI argument takes priority
    if cli_token:
        return cli_token
    # Record the flag as "tried" only when it was actually supplied. When the
    # user passes no --token at all, cli_token is None and claiming the flag
    # was consulted would make the AuthError's "tried methods" list misleading.
    if cli_token is not None:
        tried.append("CLI --token")

    # 2. Config file
    token = _read_config_token()
    if token:
        return token
    tried.append("config file")

    # 3. gh auth token command
    if _gh_available():
        try:
            result = subprocess.run(
                ["gh", "auth", "token"],
                capture_output=True,
                text=True,
                timeout=5,
                check=True,
            )
            token = result.stdout.strip()
            if token:
                return token
        except (subprocess.SubprocessError, FileNotFoundError):
            pass  # gh command failed, continue to raise AuthError
        tried.append("gh auth token")

    # All failed
    from ci_context.github.exceptions import AuthError

    raise AuthError(tried=tuple(tried))


def _read_config_token() -> str | None:
    """Read token from config file."""
    config = load_config()
    for warning in config.warnings:
        logger.warning("%s", warning)
    return config.token


def _check_config_permissions(config_path: Path) -> None:
    """Backward-compatible wrapper around the shared config check."""
    check_config_permissions(config_path)


def _gh_available() -> bool:
    """Check if gh CLI is installed."""
    return shutil.which("gh") is not None
