"""
Logging setup and log file reading.

Everything goes into one small rotating file (logs/app.log) with one short
line per event:

    2026-11-14 12:00:05 W modbus: No connection to 192.168.1.45:1502

Only events are logged (state changes, connections lost/restored, errors),
not every measurement. Measurements are stored by lib.storage instead.
Set the environment variable SOLAR_LOG_LEVEL=DEBUG to log more detail.
"""
import logging
import logging.handlers
import os
import re
import time

from lib.utils import LOG_DIR

APP_LOG = LOG_DIR / "app.log"
MAX_BYTES = 256_000
BACKUP_COUNT = 3

_FORMAT = "%(asctime)s %(levelname).1s %(name)s: %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"
_LINE = re.compile(
    r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) ([DIWEC]) ([\w.]+): (.*)$")
_LEVELS = "DIWEC"

_configured = False


class _ShortName(logging.Filter):
    """Log 'modbus' instead of 'solar.modbus' to keep the lines short."""
    def filter(self, record: logging.LogRecord) -> bool:
        if record.name.startswith("solar."):
            record.name = record.name[6:]
        return True


def setup_logging() -> None:
    global _configured
    if _configured:
        return
    _configured = True

    LOG_DIR.mkdir(exist_ok=True)
    formatter = logging.Formatter(_FORMAT, _DATEFMT)

    file_handler = logging.handlers.RotatingFileHandler(
        APP_LOG, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT,
        encoding="utf-8")
    console = logging.StreamHandler()
    for handler in (file_handler, console):
        handler.setFormatter(formatter)
        handler.addFilter(_ShortName())

    level = os.environ.get("SOLAR_LOG_LEVEL", "INFO").upper()
    app = logging.getLogger("solar")
    if level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
        level = "INFO"
    app.setLevel(level)
    app.addHandler(file_handler)
    app.addHandler(console)
    app.propagate = False

    # Connection problems are reported (once) by our own code.
    logging.getLogger("pymodbus").setLevel(logging.CRITICAL)

    # Web server problems (e.g. a crashing request) should be visible in the
    # log file as well. Uvicorn already prints them to the console itself.
    server_handler = _SharedHandler(file_handler)
    server_handler.setLevel(logging.WARNING)
    logging.getLogger("uvicorn.error").addHandler(server_handler)


class _SharedHandler(logging.Handler):
    """Forward records to another handler (so only one object owns the file)."""
    def __init__(self, target: logging.Handler):
        super().__init__()
        self._target = target

    def emit(self, record: logging.LogRecord) -> None:
        self._target.handle(record)


class LinkLog:
    """
    Log the state of a connection without repeating the same line forever.

    The first failure is logged, then only every `every`-th one, and once
    more when the connection is back.
    """
    def __init__(self, logger: logging.Logger, name: str, every: int = 120):
        self._log = logger
        self._name = name
        self._every = every
        self._fails = 0
        self._since = 0.0

    @property
    def fails(self) -> int:
        return self._fails

    def ok(self) -> None:
        if self._fails:
            self._log.info(
                "%s restored after %d failed attempts (%s)", self._name,
                self._fails, _duration(time.monotonic() - self._since))
        self._fails = 0

    def fail(self, reason: str) -> None:
        if self._fails == 0:
            self._since = time.monotonic()
            self._log.warning("%s failed: %s", self._name, reason)
        elif self._fails % self._every == 0:
            self._log.warning(
                "%s still failing after %d attempts (%s): %s", self._name,
                self._fails, _duration(time.monotonic() - self._since), reason)
        self._fails += 1


def _duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 120:
        return f"{seconds} s"
    if seconds < 7200:
        return f"{seconds // 60} min"
    return f"{seconds / 3600:.1f} h"


def read_logs(limit: int = 300, min_level: str = "I",
              search: str = "") -> list[dict]:
    """
    Return the newest `limit` log entries, oldest first.

    Lines that don't start with a timestamp (tracebacks) are attached to the
    entry before them.
    """
    min_rank = max(_LEVELS.find(min_level[:1].upper()), 0)
    search = search.lower()
    entries: list[dict] = []

    # newest file first, stop as soon as there are enough entries
    files = [APP_LOG] + [
        APP_LOG.with_name(f"{APP_LOG.name}.{i}")
        for i in range(1, BACKUP_COUNT + 1)]

    for path in files:
        if len(entries) >= limit:
            break
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as file:
                lines = file.read().splitlines()
        except OSError:
            continue

        chunk: list[dict] = []
        for line in lines:
            match = _LINE.match(line)
            if match:
                chunk.append({"time": match[1], "level": match[2],
                              "source": match[3], "msg": match[4]})
            elif chunk and line.strip():
                chunk[-1]["msg"] += "\n" + line

        chunk = [
            e for e in chunk
            if _LEVELS.find(e["level"]) >= min_rank
            and (not search or search in e["msg"].lower()
                 or search in e["source"].lower())]
        entries = chunk + entries

    return entries[-limit:]
