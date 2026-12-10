"""
Storage of the measured power values, used for the plots on the web page.

Samples are averaged per minute and stored in a small SQLite database
(logs/energy.db): one row of four integers per minute, around 40 kB per day.
Rows older than RETENTION_DAYS are removed automatically.
"""
import asyncio
import logging
import sqlite3
import threading
import time
from pathlib import Path

from lib.utils import TransferData

RETENTION_DAYS = 400
MINUTE = 60
# A measurement counts for at most this long when summing up energy, so a
# gap in the data (device off, no connection) doesn't get filled in.
MAX_SAMPLE_SPAN = 300
BUCKETS = (60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200,
           86400)

log = logging.getLogger("solar.storage")


class EnergyStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        # minute start (epoch s) -> [count, sum PV, sum grid, sum load]
        self._pending: dict[int, list[int]] = {}
        self._last_prune = 0.0
        self._ok = True

        self.path.parent.mkdir(exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(
                "CREATE TABLE IF NOT EXISTS samples ("
                "t INTEGER PRIMARY KEY, pv INTEGER, grid INTEGER, "
                "load INTEGER) WITHOUT ROWID")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.execute("PRAGMA synchronous=NORMAL")
        return db

    def add(self, data: TransferData) -> None:
        """Add a sample. Cheap, only touches memory."""
        if not data.online:
            return
        minute = int(time.time()) // MINUTE * MINUTE
        with self._lock:
            acc = self._pending.setdefault(minute, [0, 0, 0, 0])
            acc[0] += 1
            acc[1] += data.PV
            acc[2] += data.grid
            acc[3] += data.load

    def flush(self, everything: bool = False) -> None:
        """
        Write the finished minutes to disk. With everything=True the minute
        that is still running is written as well (used on shutdown).
        """
        now = time.time()
        current = int(now) // MINUTE * MINUTE
        with self._lock:
            done = [m for m in self._pending if everything or m < current]
            rows = []
            for minute in done:
                n, pv, grid, load = self._pending.pop(minute)
                rows.append((minute, round(pv / n), round(grid / n),
                             round(load / n)))

        prune = now - self._last_prune > 86400
        if not rows and not prune:
            return

        try:
            db = self._connect()
            try:
                with db:
                    db.executemany(
                        "INSERT OR REPLACE INTO samples VALUES (?, ?, ?, ?)",
                        rows)
                    if prune:
                        db.execute(
                            "DELETE FROM samples WHERE t < ?",
                            (int(now) - RETENTION_DAYS * 86400,))
                        self._last_prune = now
            finally:
                db.close()
            if not self._ok:
                log.info("Writing to %s works again", self.path.name)
            self._ok = True
        except sqlite3.Error as err:
            # the rows of this minute are lost, but don't stop anything else
            if self._ok:
                log.error("Failed to write to %s: %s", self.path.name, err)
            self._ok = False

    async def run(self) -> None:
        """Background task: flush regularly, and once more when cancelled."""
        try:
            while True:
                await asyncio.sleep(15)
                await asyncio.to_thread(self.flush)
        finally:
            self.flush(everything=True)

    def query(self, start: int, end: int, max_points: int = 360) -> dict:
        """
        Return averaged power values between start and end (epoch seconds)
        together with the energy sums in Wh. Blocking, call it in a thread.
        """
        span = max(end - start, MINUTE)
        bucket = next((b for b in BUCKETS if span / b <= max_points),
                      BUCKETS[-1])
        start -= start % bucket     # no partly filled first bucket

        db = self._connect()
        try:
            rows = db.execute(
                "SELECT t, pv, grid, load FROM samples "
                "WHERE t >= ? AND t < ? ORDER BY t", (start, end)).fetchall()
        finally:
            db.close()

        t_out: list[int] = []
        pv_out: list[int] = []
        grid_out: list[int] = []
        load_out: list[int] = []
        energy = {"pv": 0.0, "load": 0.0, "imported": 0.0, "exported": 0.0}

        key = None
        acc = [0, 0, 0, 0]

        def close_bucket():
            n = acc[0]
            t_out.append(key)
            pv_out.append(round(acc[1] / n))
            grid_out.append(round(acc[2] / n))
            load_out.append(round(acc[3] / n))

        for i, (t, pv, grid, load) in enumerate(rows):
            nxt = rows[i + 1][0] if i + 1 < len(rows) else t + MINUTE
            hours = min(nxt - t, MAX_SAMPLE_SPAN) / 3600
            energy["pv"] += pv * hours
            energy["load"] += load * hours
            # grid < 0: taking from the grid, grid > 0: returning to it
            if grid < 0:
                energy["imported"] -= grid * hours
            else:
                energy["exported"] += grid * hours

            k = t // bucket * bucket
            if k != key:
                if key is not None:
                    close_bucket()
                key = k
                acc = [0, 0, 0, 0]
            acc[0] += 1
            acc[1] += pv
            acc[2] += grid
            acc[3] += load

        if key is not None:
            close_bucket()

        return {
            "start": start, "end": end, "bucket": bucket,
            "t": t_out, "pv": pv_out, "grid": grid_out, "load": load_out,
            "energy_wh": {k: round(v) for k, v in energy.items()},
        }
