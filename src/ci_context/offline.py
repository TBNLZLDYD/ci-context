"""Offline log analysis — deterministic extraction with no GitHub dependency."""

from __future__ import annotations

import codecs

from ci_context.analysis.extractor import extract_errors
from ci_context.analysis.normalizer import normalize_to_text, truncate_log
from ci_context.analysis.patterns import get_languages, get_patterns
from ci_context.models import ExtractedError, OfflineReport


class OfflineLogError(Exception):
    """A user-actionable failure while reading or decoding a local log."""


def decode_log(data: bytes, encoding: str = "utf-8") -> str:
    """Decode log bytes, stripping a UTF-8 BOM by default."""
    normalized = encoding.strip().lower().replace("_", "-")
    codec = "utf-8-sig" if normalized in {"utf-8", "utf8", "utf-8-sig"} else encoding
    try:
        codecs.lookup(codec)
    except (LookupError, ValueError) as exc:
        raise OfflineLogError(
            f"Unknown encoding {encoding!r}. Use a Python codec name such as utf-8 or cp1252."
        ) from exc
    try:
        return data.decode(codec)
    except LookupError as exc:
        # bytes.decode() raises LookupError for non-text codecs such as "hex";
        # report it like any other unusable encoding rather than crashing.
        raise OfflineLogError(
            f"Encoding {encoding!r} is not a text encoding. "
            "Retry with --encoding and a Python text codec such as utf-8 or cp1252."
        ) from exc
    except UnicodeError as exc:
        raise OfflineLogError(
            f"Could not decode the log as {encoding}: {exc}. "
            "Retry with --encoding <name> (for example --encoding cp1252 or latin-1)."
        ) from exc


def analyze_log_text(
    text: str,
    *,
    language: str | None = None,
) -> list[ExtractedError]:
    """Normalize one log and run the existing extractor."""
    normalized_language: str | None = None
    if language is not None:
        normalized_language = language.strip().lower()
        if not get_patterns(normalized_language):
            available = ", ".join(get_languages())
            raise OfflineLogError(
                f"Unknown language {language!r}. Available languages: {available}."
            )
    normalized = normalize_to_text(truncate_log(text))
    return extract_errors(normalized, language=normalized_language)


def analyze_offline(
    data: bytes,
    *,
    source: str,
    encoding: str = "utf-8",
    language: str | None = None,
) -> OfflineReport:
    """Decode and analyze a local log into the offline-only report model."""
    text = decode_log(data, encoding)
    errors = analyze_log_text(text, language=language)
    report_encoding = (
        "utf-8"
        if encoding.strip().lower().replace("_", "-") in {"utf-8", "utf8", "utf-8-sig"}
        else encoding
    )
    return OfflineReport(
        source=source,
        encoding=report_encoding,
        language=language.strip().lower() if language is not None else None,
        errors=errors,
    )
