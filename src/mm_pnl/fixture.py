"""Load a synthetic fixture file (same row shapes as the Hyperliquid API)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .calc import MidCurve
from .models import Candle, Fill, FundingEvent


@dataclass
class FixtureData:
    meta: dict
    address: str
    start: int
    end: int
    fills: list[Fill]
    funding: list[FundingEvent]
    curves: dict[str, MidCurve]
    intervals: dict[str, str]


def iso_to_ms(s: str) -> int:
    return int(datetime.fromisoformat(s).timestamp() * 1000)


def load_fixture(path: str | Path) -> FixtureData:
    raw = json.loads(Path(path).read_text())
    meta = raw["meta"]
    interval = meta.get("candle_interval", "1m")
    curves = {
        coin: MidCurve([Candle.model_validate(c) for c in rows])
        for coin, rows in raw["candles"].items()
    }
    return FixtureData(
        meta=meta,
        address=meta["address"],
        start=iso_to_ms(meta["start"]),
        end=iso_to_ms(meta["end"]),
        fills=[Fill.model_validate(f) for f in raw["fills"]],
        funding=[FundingEvent.model_validate(f) for f in raw["funding"]],
        curves=curves,
        intervals={c: interval for c in curves},
    )
