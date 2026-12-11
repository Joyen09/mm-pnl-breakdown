"""Fetch-through-cache layer: a second run over the same range makes no API calls."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from .api import HyperliquidClient
from .cache import Cache
from .models import (
    Candle,
    Fill,
    FundingEvent,
    candle_key,
    candle_time,
    fill_key,
    fill_time,
    funding_key,
    funding_time,
)

FILL_HISTORY_LIMIT = 10_000

# Hyperliquid keeps only the latest 5000 candles per interval, so 1m bars cover
# about 3.5 days. Older periods fall back to coarser bars.
CANDLE_INTERVALS: list[tuple[str, int]] = [
    ("1m", 60_000),
    ("5m", 300_000),
    ("15m", 900_000),
    ("1h", 3_600_000),
    ("4h", 14_400_000),
    ("1d", 86_400_000),
]


@dataclass
class CandleSeries:
    coin: str
    interval: str
    interval_ms: int
    candles: list[Candle] = field(default_factory=list)


def now_ms() -> int:
    return int(time.time() * 1000)


class HyperliquidData:
    def __init__(
        self,
        client: HyperliquidClient | None = None,
        cache: Cache | None = None,
        clock: Callable[[], int] = now_ms,
    ) -> None:
        self.client = client or HyperliquidClient()
        self.cache = cache
        self.clock = clock

    def _through_cache(
        self,
        kind: str,
        scope: str,
        start: int,
        end: int,
        fetch: Callable[[int, int], list[dict]],
        key: Callable[[dict], str],
        tstamp: Callable[[dict], int],
    ) -> list[dict]:
        # Only the past can be cached as complete: never mark beyond "now".
        settled_end = min(end, self.clock())
        if self.cache and self.cache.covered(kind, scope, start, settled_end):
            return self.cache.get(kind, scope, start, end)
        rows = fetch(start, end)
        if self.cache:
            self.cache.put(kind, scope, rows, key, tstamp)
            self.cache.add_coverage(kind, scope, start, settled_end)
            return self.cache.get(kind, scope, start, end)
        return rows

    def fills(self, user: str, start: int, end: int) -> list[Fill]:
        user = user.lower()
        rows = self._through_cache(
            "fills", user, start, end,
            lambda s, e: self.client.user_fills(user, s, e), fill_key, fill_time,
        )
        return [Fill.model_validate(r) for r in rows]

    def funding(self, user: str, start: int, end: int) -> list[FundingEvent]:
        user = user.lower()
        rows = self._through_cache(
            "funding", user, start, end,
            lambda s, e: self.client.user_funding(user, s, e), funding_key, funding_time,
        )
        return [FundingEvent.model_validate(r) for r in rows]

    def candles(self, coin: str, start: int, end: int) -> CandleSeries:
        """Finest candle interval that covers [start, end]; falls back to coarser bars."""
        best: CandleSeries | None = None
        for interval, ms in CANDLE_INTERVALS:
            lo = start - (start % ms) - ms
            rows = self._through_cache(
                "candles", f"{coin}:{interval}", lo, end,
                lambda s, e, iv=interval: self.client.candles(coin, iv, s, e),
                candle_key, candle_time,
            )
            series = CandleSeries(coin, interval, ms, [Candle.model_validate(r) for r in rows])
            if best is None or (not best.candles and series.candles):
                best = series
            if series.candles and series.candles[0].t <= start and series.candles[-1].T >= min(
                end, self.clock()
            ) - ms:
                return series
        assert best is not None
        return best
