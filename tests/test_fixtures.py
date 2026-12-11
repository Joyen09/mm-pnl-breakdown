"""P2: the three synthetic fixtures behave as designed."""

from __future__ import annotations

from decimal import Decimal as D
from pathlib import Path

import pytest

from mm_pnl.calc import (
    VERDICT_INVENTORY,
    VERDICT_LOSING_SPREAD,
    VERDICT_SPREAD,
    analyze,
)
from mm_pnl.fixture import load_fixture

FIX = Path(__file__).parent / "fixtures"


def run(name):
    fx = load_fixture(FIX / f"{name}.json")
    return analyze(fx.fills, fx.funding, fx.curves, fx.start, fx.end, intervals=fx.intervals)


def assert_identity(b):
    for c in b.coins:
        assert abs(c.spread_capture + c.inventory_pnl - c.trading_pnl_at_mid) < D("1e-9")
    assert abs(b.total - (b.spread_capture + b.inventory_pnl + b.fees + b.funding)) < D("1e-9")


def test_flat_neutral():
    b = run("flat_neutral")
    assert b.spread_capture > 0
    assert abs(b.inventory_pnl) < D("0.05") * b.spread_capture  # ~0
    assert b.fees < 0
    assert b.maker_ratio == 1
    assert_identity(b)
    assert b.verdict == VERDICT_SPREAD
    assert not b.reconciliation.warn


def test_trend_long_bias():
    b = run("trend_long_bias")
    assert b.spread_capture > 0
    assert b.inventory_pnl > 0
    assert b.inventory_pnl > 10 * (b.spread_capture + b.fees)
    assert b.funding < 0  # a long position pays positive funding
    assert b.coins[0].q0 == D("0.05")
    assert b.coins[0].q_end > D("0.4")
    assert_identity(b)
    assert b.verdict == VERDICT_INVENTORY
    assert (b.skipped_spot, b.skipped_hip3) == (1, 2)
    # Starting position opened before the period: small known gap (a)
    rec = b.reconciliation
    q0 = b.coins[0]
    assert abs(rec.diff - (-q0.q0 * (q0.m_start - D("99950")))) < D("0.5")
    assert not rec.warn


def test_taker_heavy():
    b = run("taker_heavy")
    assert b.spread_capture < 0
    assert b.fees < 0
    assert b.maker_ratio < D("0.25")
    assert abs(b.inventory_pnl) < abs(b.spread_capture + b.fees)
    assert_identity(b)
    assert b.verdict == VERDICT_LOSING_SPREAD
    assert not b.reconciliation.warn


@pytest.mark.parametrize("name", ["flat_neutral", "trend_long_bias", "taker_heavy"])
def test_fixtures_are_synthetic(name):
    fx = load_fixture(FIX / f"{name}.json")
    assert fx.meta["synthetic"] is True
