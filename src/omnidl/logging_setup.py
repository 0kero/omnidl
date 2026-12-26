"""Privacy-safe rotating file logging for OmniDL (essential for frozen windowed builds)."""

from __future__ import annotations

import contextlib
import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .updater import get_data_dir

_CONFIGURED = False
_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"(sessionid|sapisid|psid|sid|csrftoken|auth_token|token|password)\s*[=:]\s*\S+",
            re.IGNORECASE,
        ),
        "[REDACTED]",
    ),
    (
        re.compile(
            r"([A-Za-z]:\\[^\s\"']*cookies[^\s\"']*\.txt|/[^\s\"']*cookies[^\s\"']*\.txt)",
            re.IGNORECASE,
        ),
        "[REDACTED]",
    ),
    (
        re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s:@]+:[^/\s@]+)@"),
        r"\1[REDACTED]@",
    ),
    (
        re.compile(r"(Authorization\s*[:=]\s*(?:Bearer|Basic)\s+)\S+", re.IGNORECASE),
        r"\1[REDACTED]",
    ),
)


class _PrivacyRedactingFilter(logging.Filter):
    """Redact potential cookies, tokens, proxy credentials, or cookie file paths before writing logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            redacted = msg
            for pat, repl in _REDACT_PATTERNS:
                redacted = pat.sub(repl, redacted)
            if redacted != msg:
                record.msg = redacted
                record.args = ()
        except Exception:
            pass
        return True


def get_log_file_path() -> Path:
    return get_data_dir() / "logs" / "omnidl.log"


def configure_logging(*, level: int = logging.INFO, force: bool = False) -> Path:
    """Attach a privacy-safe RotatingFileHandler (2 MB x 3 files) to the 'omnidl' logger."""
    global _CONFIGURED
    log_path = get_log_file_path()
    if _CONFIGURED and not force:
        return log_path

    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("omnidl")
    logger.setLevel(level)

    if force:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            with contextlib.suppress(Exception):
                handler.close()

    if not any(isinstance(h, RotatingFileHandler) for h in logger.handlers):
        handler = RotatingFileHandler(
            str(log_path),
            maxBytes=2 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        handler.addFilter(_PrivacyRedactingFilter())
        logger.addHandler(handler)

    _CONFIGURED = True
    return log_path
