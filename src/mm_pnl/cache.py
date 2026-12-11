"""SQLite cache for raw API rows plus the time ranges already fetched."""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable, Iterable
from pathlib import Path


def default_cache_path() -> Path:
    env = os.environ.get("MM_PNL_CACHE")
    if env:
        return Path(env)
    return Path.home() / ".mm-pnl" / "cache.db"


class Cache:
    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path else default_cache_path()
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.path))
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS records (
                kind TEXT NOT NULL, scope TEXT NOT NULL, key TEXT NOT NULL,
                time INTEGER NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY (kind, scope, key)
            );
            CREATE INDEX IF NOT EXISTS records_time ON records(kind, scope, time);
            CREATE TABLE IF NOT EXISTS coverage (
                kind TEXT NOT NULL, scope TEXT NOT NULL,
                start INTEGER NOT NULL, "end" INTEGER NOT NULL
            );
            """
        )

    def close(self) -> None:
        self.db.close()

    # ------------------------------------------------------------- coverage
    def _intervals(self, kind: str, scope: str) -> list[tuple[int, int]]:
        cur = self.db.execute(
            'SELECT start, "end" FROM coverage WHERE kind=? AND scope=? ORDER BY start',
            (kind, scope),
        )
        return [(int(a), int(b)) for a, b in cur.fetchall()]

    def covered(self, kind: str, scope: str, start: int, end: int) -> bool:
        return any(a <= start and b >= end for a, b in self._intervals(kind, scope))

    def add_coverage(self, kind: str, scope: str, start: int, end: int) -> None:
        if end < start:
            return
        ivs = self._intervals(kind, scope) + [(start, end)]
        ivs.sort()
        merged: list[tuple[int, int]] = []
        for a, b in ivs:
            if merged and a <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(merged[-1][1], b))
            else:
                merged.append((a, b))
        with self.db:
            self.db.execute("DELETE FROM coverage WHERE kind=? AND scope=?", (kind, scope))
            self.db.executemany(
                'INSERT INTO coverage (kind, scope, start, "end") VALUES (?,?,?,?)',
                [(kind, scope, a, b) for a, b in merged],
            )

    # -------------------------------------------------------------- records
    def put(
        self,
        kind: str,
        scope: str,
        rows: Iterable[dict],
        key: Callable[[dict], str],
        tstamp: Callable[[dict], int],
    ) -> None:
        with self.db:
            self.db.executemany(
                "INSERT OR REPLACE INTO records (kind, scope, key, time, data) VALUES (?,?,?,?,?)",
                [(kind, scope, key(r), tstamp(r), json.dumps(r)) for r in rows],
            )

    def get(self, kind: str, scope: str, start: int, end: int) -> list[dict]:
        cur = self.db.execute(
            "SELECT data FROM records WHERE kind=? AND scope=? AND time BETWEEN ? AND ? "
            "ORDER BY time, key",
            (kind, scope, start, end),
        )
        return [json.loads(d) for (d,) in cur.fetchall()]
