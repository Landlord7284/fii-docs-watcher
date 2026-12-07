"""Logging: stdout/stderr by default, optional file, optional JSON.

Requiring a log directory to exist before the robot can run would break the
"just run it from a shell" contract, and would also fight with containers and
systemd, which capture the standard streams themselves. So the default sink is
the standard streams and the file is purely additive.

Records are split by severity: WARNING and below go to stdout, ERROR and above
to stderr, so a wrapper script can treat stderr as the thing worth paging on.

The text format is for a person reading a terminal or a file: a fixed-width
prefix (time, level, the module without the package path), the message, then
the structured context as `key=value` in the order the call site gave it --
the most telling field first -- quoted only when a value has spaces. Colour
marks the level when the stream is a terminal and `NO_COLOR` is unset. JSON is
the machine format and is unaffected.

Timestamps are stamped in the source's timezone, not the host's. `formatTime`
would otherwise use libc `localtime`, which is the one place the host timezone
could leak into this program: a container left in UTC would log an event at
one date while filing it under another, for the same event. Anchoring the logs
to `clock.source_tz()` keeps `[source].timezone` the single answer to what time
it is here.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

from .clock import RetentionWindow, source_tz

if TYPE_CHECKING:
    from .config import LoggingConfig

_TIMESTAMP = "%Y-%m-%dT%H:%M:%S%z"

# Attributes present on every LogRecord; anything else was attached by us via
# `extra=` and belongs in the structured output.
_STANDARD_ATTRS = frozenset(
    vars(logging.LogRecord("", 0, "", 0, "", None, None))
) | {"asctime", "message", "taskName"}


class _SourceTimeFormatter(logging.Formatter):
    """Base class stamping records in the source's timezone."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        # camelCase because this overrides logging's own hook.
        # Resolved per call, never bound at import: the zone is installed from
        # configuration at startup, after this module is imported.
        moment = datetime.fromtimestamp(record.created, tz=source_tz())
        return moment.strftime(datefmt or _TIMESTAMP)


class _JsonFormatter(_SourceTimeFormatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": self.formatTime(record, _TIMESTAMP),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key, value in record.__dict__.items():
            if key not in _STANDARD_ATTRS and not key.startswith("_"):
                payload[key] = value
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


_PACKAGE_PREFIXES = ("fii_docs_watcher.pipeline.", "fii_docs_watcher.")
_LEVEL_WIDTH = len("WARNING")
_LOGGER_WIDTH = len("history.tickers")

_RESET = "\033[0m"
_DIM = "\033[2m"
_LEVEL_COLOURS = {
    logging.DEBUG: _DIM,
    logging.WARNING: "\033[33m",
    logging.ERROR: "\033[31m",
    logging.CRITICAL: "\033[1;31m",
}


def _short_name(name: str) -> str:
    """`fii_docs_watcher.pipeline.discover` -> `discover`; the package is implied."""
    for prefix in _PACKAGE_PREFIXES:
        if name.startswith(prefix):
            return name[len(prefix) :]
    return name


def _render_value(value: object) -> str:
    """One context value, as briefly as it can be read without ambiguity."""
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, RetentionWindow):
        text = f"{value.first.isoformat()}..{value.last.isoformat()}"
    elif isinstance(value, date):
        text = value.isoformat()
    elif isinstance(value, list | tuple | set | frozenset):
        text = ",".join(str(item) for item in value) or "-"
    else:
        text = str(value)
    if not text or any(char.isspace() for char in text) or '"' in text:
        return json.dumps(text, ensure_ascii=False)
    return text


class _TextFormatter(_SourceTimeFormatter):
    """Human-readable: a fixed prefix, the message, then the context as key=value."""

    def __init__(self, *, colour: bool = False) -> None:
        super().__init__(datefmt=_TIMESTAMP)
        self.colour = colour

    def format(self, record: logging.LogRecord) -> str:
        stamp = self.formatTime(record, _TIMESTAMP)
        level = record.levelname.ljust(_LEVEL_WIDTH)
        name = _short_name(record.name).ljust(_LOGGER_WIDTH)
        message = record.getMessage()
        # Insertion order, never sorted: the call site puts the field that
        # identifies the subject first (`scope=KNRI11`), and sorting buried it.
        context = " ".join(
            f"{key}={_render_value(value)}"
            for key, value in record.__dict__.items()
            if key not in _STANDARD_ATTRS and not key.startswith("_")
        )

        if self.colour:
            tint = _LEVEL_COLOURS.get(record.levelno, "")
            level = f"{tint}{level}{_RESET}" if tint else level
            stamp, name = f"{_DIM}{stamp}{_RESET}", f"{_DIM}{name}{_RESET}"
            context = f"{_DIM}{context}{_RESET}" if context else ""

        line = f"{stamp} {level} {name} {message}"
        if context:
            line = f"{line}  {context}"
        if record.exc_info:
            line = f"{line}\n{self.formatException(record.exc_info)}"
        return line


def _wants_colour(stream: TextIO) -> bool:
    """Colour only for a person at a terminal who has not opted out (no-color.org)."""
    if os.environ.get("NO_COLOR"):
        return False
    isatty = getattr(stream, "isatty", None)
    return bool(isatty and isatty())


class _MaxLevelFilter(logging.Filter):
    def __init__(self, maximum: int) -> None:
        super().__init__()
        self.maximum = maximum

    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno <= self.maximum


def configure(config: LoggingConfig) -> None:
    """Install handlers on the root logger. Safe to call more than once."""

    def formatter_for(stream: TextIO | None) -> logging.Formatter:
        if config.format == "json":
            return _JsonFormatter()
        return _TextFormatter(colour=stream is not None and _wants_colour(stream))

    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
    root.setLevel(getattr(logging, config.level.upper(), logging.INFO))

    stdout = logging.StreamHandler(sys.stdout)
    stdout.setFormatter(formatter_for(sys.stdout))
    stdout.addFilter(_MaxLevelFilter(logging.WARNING))
    root.addHandler(stdout)

    stderr = logging.StreamHandler(sys.stderr)
    stderr.setFormatter(formatter_for(sys.stderr))
    stderr.setLevel(logging.ERROR)
    root.addHandler(stderr)

    if config.file is not None:
        path = Path(config.file).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(path, encoding="utf-8")
        file_handler.setFormatter(formatter_for(None))
        root.addHandler(file_handler)

    # httpx narrates every request at INFO, which buries our own output.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
