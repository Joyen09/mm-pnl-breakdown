"""Generate the synthetic fixtures in tests/fixtures/.

Deterministic: running it again produces identical files. Prices, sizes and
the address are made up; nothing here comes from a real account.

    python scripts/make_fixtures.py
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timezone
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path

from mm_pnl.calc import MidCurve
from mm_pnl.models import Candle

OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
ADDRESS = "0x5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e"  # synthetic, not a real account
START = int(datetime(2026, 11, 2, tzinfo=timezone.utc).timestamp() * 1000)
HOURS = 6
END = START + HOURS * 3_600_000
MIN = 60_000
FUNDING_RATE = Decimal("0.0000125")
MAKER_FEE = Decimal("0.00015")
TAKER_FEE = Decimal("0.00045")


def q(x: Decimal | float, places: str) -> Decimal:
    return Decimal(str(x)).quantize(Decimal(places), rounding=ROUND_HALF_EVEN)


def s(x: Decimal) -> str:
    return format(x.normalize(), "f")


def make_candles(price_fn, coin="BTC") -> list[dict]:
    rows = []
    for t in range(START - 5 * MIN, END + 10 * MIN, MIN):
        o = q(price_fn(t), "0.1")
        c = q(price_fn(t + MIN), "0.1")
        h = q(max(o, c) * Decimal("1.0001"), "0.1")
        lo = q(min(o, c) * Decimal("0.9999"), "0.1")
        rows.append({"t": t, "T": t + MIN - 1, "s": coin, "i": "1m", "o": s(o), "c": s(c),
                     "h": s(h), "l": s(lo), "v": "1.5", "n": 42})
    return rows


class Book:
    """Tracks position and Hyperliquid-style average entry to emit fill rows."""

    def __init__(self, coin: str, q0: Decimal = Decimal(0), entry0: Decimal = Decimal(0)):
        self.coin = coin
        self.q = q0
        self.entry = entry0
        self.tid = 1000
        self.rows: list[dict] = []

    def fill(self, t: int, side: str, px: Decimal, sz: Decimal, crossed: bool) -> None:
        dq = sz if side == "B" else -sz
        qq = self.q
        if qq == 0 or (qq > 0) == (dq > 0):
            d = "Open Long" if dq > 0 else "Open Short"
            closed = Decimal(0)
        elif abs(dq) <= abs(qq):
            d = "Close Long" if qq > 0 else "Close Short"
            closed = (px - self.entry) * abs(dq) * (1 if qq > 0 else -1)
        else:
            d = "Long > Short" if qq > 0 else "Short > Long"
            closed = (px - self.entry) * abs(qq) * (1 if qq > 0 else -1)
        rate = TAKER_FEE if crossed else MAKER_FEE
        fee = q(px * sz * rate, "0.000001")
        self.tid += 1
        self.rows.append({
            "coin": self.coin, "px": s(px), "sz": s(sz), "side": side, "time": t,
            "startPosition": s(qq) if qq else "0.0", "dir": d,
            "closedPnl": s(q(closed, "0.000001")) if closed else "0.0",
            "hash": "0x" + hashlib.sha256(f"{self.coin}{self.tid}".encode()).hexdigest(),
            "oid": 9_000_000 + self.tid, "crossed": crossed, "fee": s(fee),
            "tid": self.tid, "feeToken": "USDC",
        })
        if qq == 0 or (qq > 0) == (dq > 0):
            self.entry = (self.entry * abs(qq) + px * abs(dq)) / (abs(qq) + abs(dq))
        elif abs(dq) > abs(qq):
            self.entry = px
        self.q = qq + dq


def quote_px(m: Decimal, side: str, half: Decimal, crossed: bool) -> Decimal:
    # maker: buy below / sell above mid; taker: buy above / sell below mid
    better = -1 if side == "B" else 1
    sign = -better if crossed else better
    return q(m + sign * half, "1")


def build(name: str, description: str, price_fn, schedule, q0="0", entry0="0",
          extras=()) -> dict:
    candles = make_candles(price_fn)
    curve = MidCurve([Candle.model_validate(c) for c in candles])
    book = Book("BTC", Decimal(q0), Decimal(entry0))
    funding = []
    hours = [START + h * 3_600_000 for h in range(1, HOURS)]
    for t, side, sz, half, crossed in schedule:
        while hours and hours[0] <= t:
            ht = hours.pop(0)
            funding.append(funding_row(ht, book.q, curve.mid_at(ht)))
        book.fill(t, side, quote_px(curve.mid_at(t), side, Decimal(half), crossed),
                  Decimal(sz), crossed)
    for ht in hours:
        funding.append(funding_row(ht, book.q, curve.mid_at(ht)))
    fills = sorted(book.rows + list(extras), key=lambda r: (r["time"], r["tid"]))
    return {
        "meta": {
            "name": name, "description": description, "synthetic": True,
            "address": ADDRESS,
            "start": datetime.fromtimestamp(START / 1000, timezone.utc).isoformat(),
            "end": datetime.fromtimestamp(END / 1000, timezone.utc).isoformat(),
            "candle_interval": "1m",
        },
        "fills": fills,
        "funding": funding,
        "candles": {"BTC": candles},
    }


def funding_row(t: int, pos: Decimal, mark: Decimal) -> dict:
    usdc = q(-pos * mark * FUNDING_RATE, "0.000001")
    return {"time": t, "hash": "0x" + "0" * 64,
            "delta": {"type": "funding", "coin": "BTC", "usdc": s(usdc) if usdc else "0.0",
                      "szi": s(pos) if pos else "0.0", "fundingRate": s(FUNDING_RATE),
                      "nSamples": None}}


def wave(amplitude: float, period_min: float):
    return lambda t: amplitude * math.sin(2 * math.pi * (t - START) / (period_min * MIN))


def flat_neutral() -> dict:
    w = wave(40, 47)
    price = lambda t: 100_000 + w(t)  # noqa: E731
    sched = []
    for i, t in enumerate(range(START + 2 * MIN + 7_000, END - MIN, 4 * MIN)):
        sched.append((t, "B" if i % 2 == 0 else "A", "0.01", "30", False))
    return build("flat_neutral",
                 "Sideways price; the bot alternates buys below mid and sells above mid.",
                 price, sched)


def trend_long_bias() -> dict:
    w = wave(15, 31)
    price = lambda t: 100_000 + 3_000 * (t - START) / (HOURS * 3_600_000) + w(t)  # noqa: E731
    sched = []
    for i, t in enumerate(range(START + MIN + 13_000, END - MIN, 3 * MIN)):
        sched.append((t, "A" if i % 3 == 2 else "B", "0.01", "30", False))

    def other(coin, tid, t, px):
        return {"coin": coin, "px": px, "sz": "1.0", "side": "B", "time": t,
                "startPosition": "0.0", "dir": "Buy", "closedPnl": "0.0",
                "hash": "0x" + hashlib.sha256(coin.encode() + bytes([tid % 256])).hexdigest(),
                "oid": 8_000_000 + tid, "crossed": True, "fee": "0.01", "tid": tid,
                "feeToken": "USDC"}

    extras = [
        other("@107", 1, START + 30 * MIN, "25.1"),          # spot: skipped
        other("xyz:TSLA", 2, START + 40 * MIN, "251.3"),     # HIP-3: skipped
        other("xyz:TSLA", 3, START + 50 * MIN, "252.0"),
    ]
    return build("trend_long_bias",
                 "Price trends up ~3%; the bot quotes both sides with a long bias and "
                 "builds a long position. Starts the period already holding 0.05 BTC.",
                 price, sched, q0="0.05", entry0="99950", extras=extras)


def taker_heavy() -> dict:
    w = wave(25, 53)
    price = lambda t: 100_000 + w(t)  # noqa: E731
    sched = []
    for i, t in enumerate(range(START + 3 * MIN + 5_000, END - MIN, 4 * MIN)):
        crossed = i % 5 != 0
        sched.append((t, "B" if i % 2 == 0 else "A", "0.01", "15" if crossed else "30",
                      crossed))
    return build("taker_heavy",
                 "Sideways price; 80% of fills cross the spread and pay taker fees.",
                 price, sched)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for fx in (flat_neutral(), trend_long_bias(), taker_heavy()):
        path = OUT / f"{fx['meta']['name']}.json"
        path.write_text(json.dumps(fx, indent=1) + "\n")
        print(f"wrote {path} ({len(fx['fills'])} fills)")


if __name__ == "__main__":
    main()
