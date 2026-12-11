"""P1: pagination, de-duplication, retry/backoff and the SQLite cache.

All HTTP is faked with httpx.MockTransport; no network is used.
"""

from __future__ import annotations

import json

import httpx
import pytest

from mm_pnl.api import HyperliquidAPIError, HyperliquidClient
from mm_pnl.cache import Cache
from mm_pnl.data import HyperliquidData

ADDR = "0x" + "ab" * 20
T0 = 1_780_000_000_000


def make_fill(tid: int, t: int) -> dict:
    return {
        "coin": "BTC", "px": "100000", "sz": "0.01", "side": "B" if tid % 2 else "A",
        "time": t, "startPosition": "0", "dir": "Open Long", "closedPnl": "0",
        "hash": f"0x{tid:064x}", "oid": tid, "crossed": False, "fee": "0.15",
        "tid": tid, "feeToken": "USDC",
    }


class FakeInfoServer:
    """Serves a fixed list of fills with a page size, like userFillsByTime."""

    def __init__(self, fills: list[dict], page_size: int = 2000, funding=None, candles=None):
        self.fills = sorted(fills, key=lambda f: (f["time"], f["tid"]))
        self.page_size = page_size
        self.funding = funding or []
        self.candles = candles or []
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        if body["type"] == "userFillsByTime":
            rows = [f for f in self.fills if body["startTime"] <= f["time"] <= body["endTime"]]
        elif body["type"] == "userFunding":
            rows = [f for f in self.funding if body["startTime"] <= f["time"] <= body["endTime"]]
        elif body["type"] == "candleSnapshot":
            r = body["req"]
            rows = [c for c in self.candles if r["startTime"] <= c["t"] <= r["endTime"]]
        else:
            return httpx.Response(400, json={"error": "unknown"})
        return httpx.Response(200, json=rows[: self.page_size])


def client_for(handler, **kw) -> HyperliquidClient:
    return HyperliquidClient(transport=httpx.MockTransport(handler), sleep=lambda s: None, **kw)


# ------------------------------------------------------------------ paging
@pytest.mark.parametrize("page_size", [500, 2000])
def test_pagination_no_duplicates_no_gaps_at_boundaries(page_size):
    fills = []
    tid = 1
    t = T0
    # 2600 fills; every 7th group of 3 shares one millisecond so page edges
    # regularly fall inside a same-timestamp group.
    while tid <= 2600:
        for _ in range(3 if tid % 7 == 0 else 1):
            fills.append(make_fill(tid, t))
            tid += 1
        t += 1000
    server = FakeInfoServer(fills, page_size=page_size)
    client = client_for(server)

    got = client.user_fills(ADDR, T0, t)
    tids = [f["tid"] for f in got]
    assert len(tids) == len(set(tids)), "duplicate tid across page boundary"
    assert sorted(tids) == [f["tid"] for f in fills], "missing tid at page boundary"
    assert len(server.requests) >= 2
    # every follow-up page starts at the previous page's last time
    for prev, nxt in zip(server.requests, server.requests[1:]):
        assert nxt["startTime"] >= prev["startTime"]


def test_pagination_boundary_group_split_exactly_at_page_edge():
    # Page size 500: fills 499..502 share one timestamp, the page cuts after 500.
    fills = [make_fill(i, T0 + i * 10) for i in range(1, 499)]
    fills += [make_fill(i, T0 + 5_000) for i in range(499, 503)]
    fills += [make_fill(i, T0 + 6_000 + i) for i in range(503, 900)]
    server = FakeInfoServer(fills, page_size=500)
    got = client_for(server).user_fills(ADDR, T0, T0 + 100_000)
    assert [f["tid"] for f in got] == list(range(1, 900))


def test_short_page_stops_without_extra_request():
    server = FakeInfoServer([make_fill(i, T0 + i) for i in range(1, 11)])
    client = client_for(server)
    client.user_fills(ADDR, T0, T0 + 1000)
    assert client.calls == 1


# ------------------------------------------------------------------ retry
def test_retries_on_429_and_5xx_with_growing_backoff():
    statuses = [429, 502, 503]
    sleeps: list[float] = []

    def handler(request):
        if statuses:
            return httpx.Response(statuses.pop(0))
        return httpx.Response(200, json=[])

    client = HyperliquidClient(
        transport=httpx.MockTransport(handler), sleep=sleeps.append, base_delay=1.0
    )
    assert client.post({"type": "userFunding"}) == []
    assert client.calls == 4
    assert len(sleeps) == 3
    # delay_k = base*2^k + jitter in [0, base*2^k]
    for k, s in enumerate(sleeps):
        assert 2**k <= s <= 2 * 2**k


def test_gives_up_after_five_retries():
    client = client_for(lambda r: httpx.Response(500))
    with pytest.raises(HyperliquidAPIError):
        client.post({"type": "userFunding"})
    assert client.calls == 6  # 1 try + 5 retries


def test_4xx_is_not_retried():
    client = client_for(lambda r: httpx.Response(422, text="bad"))
    with pytest.raises(HyperliquidAPIError):
        client.post({"type": "x"})
    assert client.calls == 1


def test_network_error_is_retried():
    n = {"i": 0}

    def handler(request):
        n["i"] += 1
        if n["i"] == 1:
            raise httpx.ConnectError("boom")
        return httpx.Response(200, json=[1])

    client = client_for(handler)
    assert client.post({}) == [1]
    assert client.calls == 2


# ------------------------------------------------------------------ cache
def _candles(start, n, ms=60_000):
    return [
        {"t": start + i * ms, "T": start + (i + 1) * ms - 1, "o": "100", "h": "101",
         "l": "99", "c": "100.5", "v": "1", "n": 3, "s": "BTC", "i": "1m"}
        for i in range(n)
    ]


def test_second_run_makes_zero_api_calls(tmp_path):
    fills = [make_fill(i, T0 + i * 60_000) for i in range(1, 50)]
    funding = [
        {"time": T0 + h * 3_600_000, "hash": "0x0",
         "delta": {"type": "funding", "coin": "BTC", "usdc": "-0.1", "szi": "0.01",
                   "fundingRate": "0.0000125"}}
        for h in range(3)
    ]
    server = FakeInfoServer(fills, funding=funding, candles=_candles(T0 - 120_000, 300))
    db = tmp_path / "cache.db"
    end = T0 + 3 * 3_600_000
    clock = lambda: end + 86_400_000  # noqa: E731 - the period is in the past

    def run():
        client = client_for(server)
        data = HyperliquidData(client, Cache(db), clock=clock)
        f = data.fills(ADDR, T0, end)
        fu = data.funding(ADDR, T0, end)
        c = data.candles("BTC", T0, T0 + 200 * 60_000)
        return client.calls, f, fu, c

    calls1, f1, fu1, c1 = run()
    calls2, f2, fu2, c2 = run()
    assert calls1 > 0
    assert calls2 == 0
    assert [x.tid for x in f1] == [x.tid for x in f2] and len(f2) == 49
    assert len(fu2) == 3 and len(c2.candles) == len(c1.candles) > 0


def test_cache_does_not_mark_future_as_covered(tmp_path):
    server = FakeInfoServer([make_fill(1, T0)])
    data = HyperliquidData(client_for(server), Cache(tmp_path / "c.db"), clock=lambda: T0 + 10)
    data.fills(ADDR, T0, T0 + 1_000_000)
    n = len(server.requests)
    # "now" moved forward: the not-yet-settled tail has to be fetched again
    data.clock = lambda: T0 + 500_000
    data.fills(ADDR, T0, T0 + 1_000_000)
    assert len(server.requests) == n + 1


def test_candle_fallback_to_coarser_interval(tmp_path):
    # 1m bars only cover the last part of the window; 5m bars cover all of it.
    start, end = T0, T0 + 6 * 3_600_000

    def handler(request):
        body = json.loads(request.content)
        r = body["req"]
        if r["interval"] == "1m":
            rows = _candles(end - 60 * 60_000, 60)
        else:
            rows = [c | {"i": r["interval"]} for c in _candles(start - 600_000, 80, 300_000)]
        rows = [c for c in rows if r["startTime"] <= c["t"] <= r["endTime"]]
        return httpx.Response(200, json=rows)

    data = HyperliquidData(client_for(handler), Cache(tmp_path / "c.db"), clock=lambda: end * 2)
    series = data.candles("BTC", start, end)
    assert series.interval == "5m"
