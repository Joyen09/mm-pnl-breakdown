"""P2: decomposition formulas, identity, extra metrics, verdict."""

from __future__ import annotations

import random
from decimal import Decimal as D

import pytest

from mm_pnl.calc import (
    VERDICT_INVENTORY,
    VERDICT_LOSING_SPREAD,
    VERDICT_SPREAD,
    MidCurve,
    analyze,
    check_closed_pnl_convention,
    compute_coin,
    verdict,
)
from mm_pnl.models import Candle, Fill, FundingEvent

MIN = 60_000
T0 = 1_780_000_000_000 - (1_780_000_000_000 % MIN)


def candle(i: int, o, c) -> Candle:
    return Candle(t=T0 + i * MIN, T=T0 + (i + 1) * MIN - 1, o=D(str(o)), h=D(str(max(o, c))),
                  l=D(str(min(o, c))), c=D(str(c)))


def fill(tid, t, side, px, sz="1", crossed=False, fee="0", start_pos="0", closed="0",
         coin="BTC") -> Fill:
    return Fill(coin=coin, px=D(str(px)), sz=D(sz), side=side, time=t, tid=tid,
                crossed=crossed, fee=D(fee), startPosition=D(start_pos), closedPnl=D(closed))


# ------------------------------------------------------------------ mid curve
def test_mid_interpolates_inside_candle():
    curve = MidCurve([candle(0, 100, 110)])
    assert curve.mid_at(T0) == D(100)
    assert curve.mid_at(T0 + MIN - 1) == D(110)
    half = curve.mid_at(T0 + (MIN - 1) // 2)
    assert D(104) < half < D(106)
    assert curve.open_at(T0 + 5) == D(100)
    assert curve.close_at(T0 + 5) == D(110)


def test_mid_in_gap_uses_previous_close():
    curve = MidCurve([candle(0, 100, 101), candle(5, 102, 103)])
    assert curve.mid_at(T0 + 3 * MIN) == D(101)


# ------------------------------------------------------------- hand example
def test_hand_computed_example():
    # Flat candles at 100 then 110 then 120 (open == close inside each minute).
    curve = MidCurve([candle(0, 100, 100), candle(1, 110, 110), candle(2, 120, 120)])
    fills = [
        fill(1, T0 + 10_000, "B", 99, fee="0.1"),          # buy 1 @ 99, mid 100
        fill(2, T0 + MIN + 10_000, "B", 109, fee="0.1", start_pos="1"),  # mid 110
        fill(3, T0 + 2 * MIN + 10_000, "A", 121, fee="-0.05", start_pos="2"),  # mid 120
    ]
    funding = [FundingEvent.model_validate(
        {"time": T0 + 90_000, "delta": {"coin": "BTC", "usdc": "-0.2"}})]
    r = compute_coin("BTC", fills, funding, curve, T0, T0 + 3 * MIN)
    # spread: buy 1 below mid -> +1, +1, sell 1 above mid -> +1
    assert r.spread_capture == D(3)
    # inventory: Q0=0; Q1=1 over 100->110 = 10; Q2=2 over 110->120 = 20; Q3=1, end=120 -> 0
    assert r.inventory_pnl == D(30)
    assert r.fees == D("-0.15")
    assert r.funding == D("-0.2")
    assert r.total == D("32.65")
    assert r.q_end == D(1)
    assert r.max_abs_q == D(2)
    assert r.max_notional == D(240)
    # identity
    assert r.spread_capture + r.inventory_pnl == r.trading_pnl_at_mid


def test_markout_sign_and_weighting():
    # price jumps from 100 to 110 one minute after a buy -> +1000 bps
    curve = MidCurve([candle(0, 100, 100), candle(1, 110, 110), *[
        candle(i, 110, 110) for i in range(2, 10)]])
    buy = fill(1, T0, "B", 100)
    r = compute_coin("BTC", [buy], [], curve, T0, T0 + 10 * MIN)
    assert r.markout_sum["1m"] / r.markout_weight["1m"] == D(1000)
    sell = fill(1, T0, "A", 100)
    r = compute_coin("BTC", [sell], [], curve, T0, T0 + 10 * MIN)
    assert r.markout_sum["5m"] / r.markout_weight["5m"] == D(-1000)


def test_maker_ratio_by_notional():
    curve = MidCurve([candle(i, 100, 100) for i in range(5)])
    fills = [fill(1, T0 + 1, "B", 100, "3", crossed=False),
             fill(2, T0 + 2, "A", 100, "1", crossed=True, start_pos="3")]
    b = analyze(fills, [], {"BTC": curve}, T0, T0 + 5 * MIN)
    assert b.maker_ratio == D("0.75")


# --------------------------------------------------------------- identity
@pytest.mark.parametrize("seed", range(20))
def test_identity_random(seed):
    rng = random.Random(seed)
    n_candles = 120
    price = 1000.0
    candles = []
    for i in range(n_candles):
        o = round(price, 2)
        price *= 1 + rng.gauss(0, 0.002)
        candles.append(candle(i, o, round(price, 2)))
    curve = MidCurve(candles)
    q0 = D(str(round(rng.uniform(-5, 5), 3)))
    fills, pos = [], q0
    for tid in range(rng.randint(1, 200)):
        t = T0 + rng.randint(0, n_candles * MIN - 1)
        fills.append((t, tid))
    fills.sort()
    out = []
    for t, tid in fills:
        side = rng.choice("BA")
        sz = D(str(round(rng.uniform(0.001, 3), 3)))
        px = curve.mid_at(t) * D(str(1 + rng.uniform(-0.003, 0.003)))
        out.append(fill(tid, t, side, px.quantize(D("0.01")), str(sz), rng.random() < 0.3,
                        str(round(rng.uniform(-0.01, 0.5), 4)), str(pos)))
        pos += sz if side == "B" else -sz
    start, end = T0 + rng.randint(0, 5) * MIN, T0 + n_candles * MIN
    out = [f for f in out if start <= f.time < end]
    if out:
        out[0] = out[0].model_copy(update={"startPosition": q0})
    b = analyze(out, [], {"BTC": curve}, start, end)
    r = b.coins[0]
    p = sum((-f.signed_sz * f.px for f in out), D(0))
    rhs = p + r.q_end * r.m_end - r.q0 * r.m_start
    assert abs((r.spread_capture + r.inventory_pnl) - rhs) < D("1e-9")


# ---------------------------------------------------------------- verdict
@pytest.mark.parametrize(
    "s,i,f,expected",
    [
        (10, 2, -3, VERDICT_SPREAD),
        (10, -6.9, -3, VERDICT_SPREAD),
        (10, 7, -3, VERDICT_INVENTORY),
        (10, -50, -3, VERDICT_INVENTORY),
        (-1, 0.5, -3, VERDICT_LOSING_SPREAD),
        (-1, 5, -3, VERDICT_INVENTORY),
    ],
)
def test_verdict_rules(s, i, f, expected):
    assert verdict(D(str(s)), D(str(i)), D(str(f))) == expected


# ------------------------------------------------------------ skip + recon
def test_spot_and_hip3_are_skipped_and_counted():
    curve = MidCurve([candle(i, 100, 100) for i in range(5)])
    fills = [fill(1, T0 + 1, "B", 99), fill(2, T0 + 2, "B", 5, coin="@107"),
             fill(3, T0 + 3, "B", 5, coin="xyz:TSLA"), fill(4, T0 + 4, "A", 5, coin="xyz:TSLA")]
    b = analyze(fills, [], {"BTC": curve}, T0, T0 + 5 * MIN)
    assert [c.coin for c in b.coins] == ["BTC"]
    assert (b.skipped_spot, b.skipped_hip3) == (1, 2)


def test_reconciliation_matches_when_starting_flat():
    curve = MidCurve([candle(0, 100, 100), candle(1, 110, 110), candle(2, 105, 105)])
    fills = [fill(1, T0 + 1, "B", 99, "2", fee="0.2"),
             fill(2, T0 + MIN + 1, "A", 111, "1", fee="0.1", start_pos="2", closed="12")]
    b = analyze(fills, [], {"BTC": curve}, T0, T0 + 3 * MIN)
    rec = b.reconciliation
    # HL: closed 12 - fees 0.3 + unrealized 1*(105-99)=6 -> 17.7
    assert rec.hyperliquid_total == D("17.7")
    assert rec.tool_total == b.total
    assert abs(rec.diff) < D("1e-9")
    assert not rec.warn


def test_reconciliation_warns_on_large_gap():
    curve = MidCurve([candle(0, 100, 100), candle(1, 100, 100)])
    # closedPnl inconsistent with prices -> big gap
    fills = [fill(1, T0 + 1, "A", 100, "1", start_pos="1", closed="50")]
    b = analyze(fills, [], {"BTC": curve}, T0, T0 + 2 * MIN)
    assert b.reconciliation.warn


def test_closed_pnl_convention_detection():
    gross = [fill(1, T0, "B", 100, "1", fee="0.5"),
             fill(2, T0 + 1, "A", 110, "1", fee="0.5", start_pos="1", closed="10")]
    assert "gross" in check_closed_pnl_convention(gross)["conclusion"]
    net = [fill(1, T0, "B", 100, "1", fee="0.5"),
           fill(2, T0 + 1, "A", 110, "1", fee="0.5", start_pos="1", closed="9.5")]
    assert "net" in check_closed_pnl_convention(net)["conclusion"]
    unknown_history = [fill(2, T0 + 1, "A", 110, "1", fee="0.5", start_pos="1", closed="9.5")]
    assert check_closed_pnl_convention(unknown_history)["conclusion"] == "inconclusive"
