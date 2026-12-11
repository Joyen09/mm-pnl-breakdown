"""Read-only client for `POST https://api.hyperliquid.xyz/info`.

Only the public `/info` endpoint is used. This module never calls `/exchange`
and never needs a private key.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from typing import Any

import httpx

API_URL = "https://api.hyperliquid.xyz/info"

# The docs give both 500 and 2000 as the page size of userFillsByTime. A page
# shorter than the smaller of the two is certainly the last one.
MIN_FULL_PAGE = 500


class HyperliquidAPIError(RuntimeError):
    pass


class HyperliquidClient:
    def __init__(
        self,
        base_url: str = API_URL,
        transport: httpx.BaseTransport | None = None,
        max_retries: int = 5,
        base_delay: float = 0.5,
        max_delay: float = 30.0,
        timeout: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
    ) -> None:
        self.base_url = base_url
        self.max_retries = max_retries
        self.base_delay = base_delay
        self.max_delay = max_delay
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._http = httpx.Client(transport=transport, timeout=timeout)
        self.calls = 0  # number of HTTP requests actually sent

    def close(self) -> None:
        self._http.close()

    # ------------------------------------------------------------------ core
    def post(self, body: dict[str, Any]) -> Any:
        """POST with exponential backoff + jitter on 429 / 5xx / network errors."""
        last_err: Exception | None = None
        for attempt in range(self.max_retries + 1):
            self.calls += 1
            try:
                resp = self._http.post(self.base_url, json=body)
            except httpx.TransportError as exc:
                last_err = exc
            else:
                if resp.status_code == 429 or resp.status_code >= 500:
                    last_err = HyperliquidAPIError(
                        f"HTTP {resp.status_code} from {self.base_url}"
                    )
                elif resp.status_code >= 400:
                    raise HyperliquidAPIError(
                        f"HTTP {resp.status_code} from {self.base_url}: {resp.text[:200]}"
                    )
                else:
                    return resp.json()
            if attempt == self.max_retries:
                break
            delay = min(self.max_delay, self.base_delay * (2**attempt))
            self._sleep(delay + self._rng.uniform(0, delay))
        raise HyperliquidAPIError(
            f"giving up after {self.max_retries} retries: {last_err}"
        ) from last_err

    def paginate(
        self,
        make_body: Callable[[int, int], dict[str, Any]],
        start: int,
        end: int,
        key: Callable[[dict], str],
        tstamp: Callable[[dict], int],
    ) -> list[dict]:
        """Walk a time range page by page.

        The next page starts at the latest `time` seen so far (inclusive), so rows
        sharing that millisecond come back again and are dropped by `key`.
        Stops when a page is short, empty, or adds nothing new.
        """
        seen: dict[str, dict] = {}
        cursor = start
        while True:
            page = self.post(make_body(cursor, end)) or []
            new = 0
            for row in page:
                k = key(row)
                if k not in seen:
                    seen[k] = row
                    new += 1
            if not page or new == 0 or len(page) < MIN_FULL_PAGE:
                break
            cursor = max(tstamp(r) for r in page)
        rows = [r for r in seen.values() if start <= tstamp(r) <= end]
        rows.sort(key=lambda r: (tstamp(r), key(r)))
        return rows

    # ------------------------------------------------------------- endpoints
    def user_fills(self, user: str, start: int, end: int) -> list[dict]:
        from .models import fill_key, fill_time

        return self.paginate(
            lambda s, e: {
                "type": "userFillsByTime",
                "user": user,
                "startTime": s,
                "endTime": e,
                "aggregateByTime": False,
            },
            start,
            end,
            fill_key,
            fill_time,
        )

    def user_funding(self, user: str, start: int, end: int) -> list[dict]:
        from .models import funding_key, funding_time

        return self.paginate(
            lambda s, e: {"type": "userFunding", "user": user, "startTime": s, "endTime": e},
            start,
            end,
            funding_key,
            funding_time,
        )

    def candles(self, coin: str, interval: str, start: int, end: int) -> list[dict]:
        from .models import candle_key, candle_time

        return self.paginate(
            lambda s, e: {
                "type": "candleSnapshot",
                "req": {"coin": coin, "interval": interval, "startTime": s, "endTime": e},
            },
            start,
            end,
            candle_key,
            candle_time,
        )
