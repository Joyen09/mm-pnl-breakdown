"""Typed records for the Hyperliquid info endpoints we read."""

from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, ConfigDict

ZERO = Decimal(0)


def is_spot(coin: str) -> bool:
    return coin.startswith("@")


def is_hip3(coin: str) -> bool:
    return ":" in coin


def is_perp(coin: str) -> bool:
    return not is_spot(coin) and not is_hip3(coin)


class Fill(BaseModel):
    """One row of `userFillsByTime`."""

    model_config = ConfigDict(extra="allow")

    coin: str
    px: Decimal
    sz: Decimal
    side: str  # "B" buy / "A" sell
    time: int
    startPosition: Decimal = ZERO
    dir: str = ""
    closedPnl: Decimal = ZERO
    hash: str = ""
    oid: int = 0
    crossed: bool = False
    fee: Decimal = ZERO  # already includes builderFee; negative = maker rebate
    tid: int
    feeToken: str = "USDC"
    builderFee: Decimal | None = None

    @property
    def signed_sz(self) -> Decimal:
        return self.sz if self.side == "B" else -self.sz

    @property
    def direction(self) -> int:
        return 1 if self.side == "B" else -1


class FundingDelta(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: str = "funding"
    coin: str
    usdc: Decimal  # >0 received, <0 paid
    szi: Decimal = ZERO
    fundingRate: Decimal = ZERO


class FundingEvent(BaseModel):
    """One row of `userFunding`."""

    model_config = ConfigDict(extra="allow")

    time: int
    hash: str = ""
    delta: FundingDelta


class Candle(BaseModel):
    """One row of `candleSnapshot`."""

    model_config = ConfigDict(extra="allow")

    t: int  # open time (ms)
    T: int  # close time (ms)
    o: Decimal
    h: Decimal
    l: Decimal  # noqa: E741
    c: Decimal
    v: Decimal = ZERO
    n: int = 0


# Keys used for de-duplication and cache primary keys.
def fill_key(raw: dict) -> str:
    return str(raw["tid"])


def fill_time(raw: dict) -> int:
    return int(raw["time"])


def funding_key(raw: dict) -> str:
    # Funding rows often carry a zero hash; (time, coin) is unique per user.
    return f"{int(raw['time'])}:{raw['delta']['coin']}"


def funding_time(raw: dict) -> int:
    return int(raw["time"])


def candle_key(raw: dict) -> str:
    return str(int(raw["t"]))


def candle_time(raw: dict) -> int:
    return int(raw["t"])
