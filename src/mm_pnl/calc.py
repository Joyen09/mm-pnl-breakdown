"""PnL decomposition: spread capture, inventory, fees, funding.

For one coin, with fills i = 1..N (price p_i, signed size q_i, mid m_i, fee f_i),
start position Q_0, position after fill i Q_i, and period mids m_start / m_end:

    spread_capture = sum(-q_i * (p_i - m_i))
    inventory_pnl  = Q_0*(m_1 - m_start) + sum(Q_i*(m_{i+1} - m_i)) + Q_N*(m_end - m_N)
    fees           = -sum(f_i)
    funding        = sum(funding usdc)
    total          = spread_capture + inventory_pnl + fees + funding

spread_capture + inventory_pnl == sum(-q_i*p_i) + Q_N*m_end - Q_0*m_start exactly.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from decimal import Decimal

from .models import ZERO, Candle, Fill, FundingEvent, is_hip3, is_perp, is_spot

ONE = Decimal(1)
BPS = Decimal(10_000)
MARKOUT_HORIZONS_MS = {"1m": 60_000, "5m": 300_000}


class MidCurve:
    """Mid-price approximation from OHLC candles.

    Inside a candle the mid is interpolated linearly between open and close by
    time. Between candles (gaps) the previous close is used.
    """

    def __init__(self, candles: list[Candle]):
        self.candles = sorted(candles, key=lambda c: c.t)
        self._t = [c.t for c in self.candles]
        if not self.candles:
            raise ValueError("no candles: cannot approximate the mid price")

    @property
    def last_time(self) -> int:
        return self.candles[-1].T

    def _idx(self, ts: int) -> int:
        """Index of the last candle with t <= ts, or -1."""
        return bisect.bisect_right(self._t, ts) - 1

    def mid_at(self, ts: int) -> Decimal:
        i = self._idx(ts)
        if i < 0:
            return self.candles[0].o
        c = self.candles[i]
        if ts > c.T:
            return c.c
        span = c.T - c.t
        if span <= 0:
            return c.c
        frac = Decimal(ts - c.t) / Decimal(span)
        return c.o + (c.c - c.o) * frac

    def open_at(self, ts: int) -> Decimal:
        """m_start: open of the candle containing ts."""
        i = self._idx(ts)
        if i < 0:
            return self.candles[0].o
        c = self.candles[i]
        return c.o if ts <= c.T else c.c

    def close_at(self, ts: int) -> Decimal:
        """m_end: close of the candle containing ts."""
        i = self._idx(ts)
        if i < 0:
            return self.candles[0].o
        return self.candles[i].c

    def closes_between(self, start: int, end: int) -> list[tuple[int, Decimal]]:
        return [(c.T, c.c) for c in self.candles if start < c.T < end]


@dataclass
class Event:
    time: int
    component: str  # spread | inventory | fees | funding
    value: Decimal


@dataclass
class CoinResult:
    coin: str
    spread_capture: Decimal = ZERO
    inventory_pnl: Decimal = ZERO
    fees: Decimal = ZERO
    funding: Decimal = ZERO
    q0: Decimal = ZERO
    q_end: Decimal = ZERO
    m_start: Decimal = ZERO
    m_end: Decimal = ZERO
    n_fills: int = 0
    volume: Decimal = ZERO  # USDC notional
    maker_volume: Decimal = ZERO
    max_abs_q: Decimal = ZERO
    max_notional: Decimal = ZERO
    trading_pnl_at_mid: Decimal = ZERO  # identity right-hand side
    closed_pnl: Decimal = ZERO
    fee_paid: Decimal = ZERO  # sum(f_i)
    unrealized_end: Decimal = ZERO  # Q_N * (m_end - avg entry), HL convention
    markout_sum: dict[str, Decimal] = field(default_factory=dict)
    markout_weight: dict[str, Decimal] = field(default_factory=dict)
    path: list[tuple[int, Decimal, Decimal]] = field(default_factory=list)  # (t, mid, Q)
    events: list[Event] = field(default_factory=list)
    candle_interval: str = "1m"

    @property
    def total(self) -> Decimal:
        return self.spread_capture + self.inventory_pnl + self.fees + self.funding


def compute_coin(
    coin: str,
    fills: list[Fill],
    funding: list[FundingEvent],
    curve: MidCurve,
    start: int,
    end: int,
    candle_interval: str = "1m",
) -> CoinResult:
    """Decompose one coin over [start, end) (milliseconds)."""
    fills = sorted((f for f in fills if f.coin == coin), key=lambda f: (f.time, f.tid))
    r = CoinResult(coin=coin, candle_interval=candle_interval)
    r.n_fills = len(fills)
    r.q0 = fills[0].startPosition if fills else ZERO
    r.m_start = curve.open_at(start)
    r.m_end = curve.close_at(end - 1)

    # Price path: start, candle closes, fills, end. Position changes at fills.
    points: list[tuple[int, int, Decimal, Fill | None]] = [(start, 0, r.m_start, None)]
    points += [(t, 1, m, None) for t, m in curve.closes_between(start, end)]
    points += [(f.time, 2, curve.mid_at(f.time), f) for f in fills]
    points.append((end, 3, r.m_end, None))
    points.sort(key=lambda p: (p[0], p[1], p[3].tid if p[3] else 0))

    q = r.q0
    prev_m = r.m_start
    entry = r.m_start  # unknown opening price of Q_0 -> assume m_start (see report)
    r.max_abs_q = abs(q)
    r.max_notional = abs(q) * r.m_start
    r.path.append((start, r.m_start, q))
    for t, _, m, f in points[1:]:
        inv = q * (m - prev_m)
        r.inventory_pnl += inv
        if inv:
            r.events.append(Event(t, "inventory", inv))
        prev_m = m
        r.max_notional = max(r.max_notional, abs(q) * m)
        if f is None:
            r.path.append((t, m, q))
            continue
        dq = f.signed_sz
        s = -dq * (f.px - m)
        r.spread_capture += s
        r.fees -= f.fee
        r.fee_paid += f.fee
        r.closed_pnl += f.closedPnl
        r.trading_pnl_at_mid -= dq * f.px
        r.events.append(Event(t, "spread", s))
        r.events.append(Event(t, "fees", -f.fee))
        notional = f.sz * f.px
        r.volume += notional
        if not f.crossed:
            r.maker_volume += notional
        # average entry, Hyperliquid style: adds average in, reductions keep it,
        # a flip resets it to the fill price.
        if q == 0 or (q > 0) == (dq > 0):
            entry = (entry * abs(q) + f.px * abs(dq)) / (abs(q) + abs(dq))
        elif abs(dq) > abs(q):
            entry = f.px
        q += dq
        r.max_abs_q = max(r.max_abs_q, abs(q))
        r.max_notional = max(r.max_notional, abs(q) * m)
        r.path.append((t, m, q))
        # markouts
        for name, h in MARKOUT_HORIZONS_MS.items():
            if f.time + h <= curve.last_time and m:
                later = curve.mid_at(f.time + h)
                bps = Decimal(f.direction) * (later - m) / m * BPS
                r.markout_sum[name] = r.markout_sum.get(name, ZERO) + bps * notional
                r.markout_weight[name] = r.markout_weight.get(name, ZERO) + notional

    r.q_end = q
    r.trading_pnl_at_mid += r.q_end * r.m_end - r.q0 * r.m_start
    r.unrealized_end = q * (r.m_end - entry) if q else ZERO

    for ev in funding:
        if ev.delta.coin == coin and start <= ev.time < end:
            r.funding += ev.delta.usdc
            r.events.append(Event(ev.time, "funding", ev.delta.usdc))
    r.events.sort(key=lambda e: e.time)
    return r


# --------------------------------------------------------------- aggregate
VERDICT_SPREAD = "Most of the PnL came from capturing the spread."
VERDICT_INVENTORY = (
    "Most of the PnL came from inventory moving with (or against) the market, "
    "not from market making."
)
VERDICT_LOSING_SPREAD = "The bot paid more in spread and fees than it earned."


def verdict(spread_capture: Decimal, inventory_pnl: Decimal, fees: Decimal) -> str:
    mm = spread_capture + fees
    if mm > 0 and abs(inventory_pnl) < mm:
        return VERDICT_SPREAD
    if abs(inventory_pnl) >= abs(mm):
        return VERDICT_INVENTORY
    return VERDICT_LOSING_SPREAD  # mm < 0 and |inventory| < |mm|


@dataclass
class Reconciliation:
    closed_pnl: Decimal
    fees_paid: Decimal
    funding: Decimal
    unrealized_end: Decimal
    hyperliquid_total: Decimal
    tool_total: Decimal
    closed_pnl_net_of_fee: bool

    @property
    def diff(self) -> Decimal:
        return self.tool_total - self.hyperliquid_total

    @property
    def diff_ratio(self) -> Decimal | None:
        if self.hyperliquid_total == 0:
            return None if self.diff != 0 else ZERO
        return self.diff / abs(self.hyperliquid_total)

    @property
    def warn(self) -> bool:
        ratio = self.diff_ratio
        return ratio is None or abs(ratio) > Decimal("0.01")


@dataclass
class Breakdown:
    start: int
    end: int
    coins: list[CoinResult]
    skipped_spot: int = 0
    skipped_hip3: int = 0
    closed_pnl_net_of_fee: bool = False

    def _sum(self, attr: str) -> Decimal:
        return sum((getattr(c, attr) for c in self.coins), ZERO)

    @property
    def spread_capture(self) -> Decimal:
        return self._sum("spread_capture")

    @property
    def inventory_pnl(self) -> Decimal:
        return self._sum("inventory_pnl")

    @property
    def fees(self) -> Decimal:
        return self._sum("fees")

    @property
    def funding(self) -> Decimal:
        return self._sum("funding")

    @property
    def total(self) -> Decimal:
        return self.spread_capture + self.inventory_pnl + self.fees + self.funding

    @property
    def trading_pnl_at_mid(self) -> Decimal:
        return self._sum("trading_pnl_at_mid")

    @property
    def volume(self) -> Decimal:
        return self._sum("volume")

    @property
    def n_fills(self) -> int:
        return sum(c.n_fills for c in self.coins)

    @property
    def maker_ratio(self) -> Decimal | None:
        v = self.volume
        return self._sum("maker_volume") / v if v else None

    def markout_bps(self, horizon: str) -> Decimal | None:
        s = sum((c.markout_sum.get(horizon, ZERO) for c in self.coins), ZERO)
        w = sum((c.markout_weight.get(horizon, ZERO) for c in self.coins), ZERO)
        return s / w if w else None

    @property
    def max_notional(self) -> Decimal:
        return max((c.max_notional for c in self.coins), default=ZERO)

    @property
    def verdict(self) -> str:
        return verdict(self.spread_capture, self.inventory_pnl, self.fees)

    @property
    def reconciliation(self) -> Reconciliation:
        closed = self._sum("closed_pnl")
        fee_paid = self._sum("fee_paid")
        unreal = self._sum("unrealized_end")
        hl = closed + self.funding + unreal
        if not self.closed_pnl_net_of_fee:
            hl -= fee_paid
        return Reconciliation(
            closed, fee_paid, self.funding, unreal, hl, self.total, self.closed_pnl_net_of_fee
        )

    def events(self) -> list[Event]:
        evs = [e for c in self.coins for e in c.events]
        evs.sort(key=lambda e: e.time)
        return evs


def split_perp(fills: list[Fill]) -> tuple[list[Fill], int, int]:
    perp = [f for f in fills if is_perp(f.coin)]
    spot = sum(1 for f in fills if is_spot(f.coin))
    hip3 = sum(1 for f in fills if is_hip3(f.coin))
    return perp, spot, hip3


def analyze(
    fills: list[Fill],
    funding: list[FundingEvent],
    curves: dict[str, MidCurve],
    start: int,
    end: int,
    coin: str | None = None,
    closed_pnl_net_of_fee: bool = False,
    intervals: dict[str, str] | None = None,
) -> Breakdown:
    fills = [f for f in fills if start <= f.time < end]
    perp, n_spot, n_hip3 = split_perp(fills)
    coins = sorted(
        {f.coin for f in perp} | {e.delta.coin for e in funding if is_perp(e.delta.coin)}
    )
    if coin:
        coins = [c for c in coins if c == coin]
    results = [
        compute_coin(
            c, perp, funding, curves[c], start, end, (intervals or {}).get(c, "1m")
        )
        for c in coins
        if c in curves
    ]
    return Breakdown(start, end, results, n_spot, n_hip3, closed_pnl_net_of_fee)


def check_closed_pnl_convention(fills: list[Fill], tol: Decimal = Decimal("0.0001")) -> dict:
    """Find out whether Hyperliquid's closedPnl already has the fee taken off.

    For closing fills whose position was opened inside the window (traced from
    a flat start) the gross PnL (px - entry) * closed size is known. Count how
    often closedPnl equals gross vs gross - fee.
    """
    by_coin: dict[str, list[Fill]] = {}
    for f in sorted(fills, key=lambda f: (f.time, f.tid)):
        by_coin.setdefault(f.coin, []).append(f)
    gross_hits = net_hits = checked = 0
    for coin_fills in by_coin.values():
        q: Decimal | None = None
        entry = ZERO
        for f in coin_fills:
            if q is None or q != f.startPosition:
                # unknown history: only trust a run starting flat
                q = f.startPosition
                entry = None if q != 0 else ZERO
            dq = f.signed_sz
            if entry is not None and q != 0 and (q > 0) != (dq > 0):
                closed = min(abs(dq), abs(q))
                gross = (f.px - entry) * closed * (ONE if q > 0 else -ONE)
                if f.fee != 0:
                    checked += 1
                    err_g = abs(f.closedPnl - gross)
                    err_n = abs(f.closedPnl - (gross - f.fee))
                    # entry prices are rounded by the exchange, so accept the
                    # closer reading if it is within half a fee of closedPnl
                    if min(err_g, err_n) <= max(tol, abs(f.fee) / 2):
                        gross_hits += err_g < err_n
                        net_hits += err_n < err_g
            if entry is not None:
                if q == 0 or (q > 0) == (dq > 0):
                    entry = (entry * abs(q) + f.px * abs(dq)) / (abs(q) + abs(dq))
                elif abs(dq) > abs(q):
                    entry = f.px
            q = q + dq
    if checked == 0 or (gross_hits == 0 and net_hits == 0):
        conclusion = "inconclusive"
    elif gross_hits > net_hits:
        conclusion = "closedPnl is gross (fee NOT deducted)"
    else:
        conclusion = "closedPnl is net (fee already deducted)"
    return {"checked": checked, "match_gross": gross_hits, "match_net": net_hits,
            "conclusion": conclusion}
