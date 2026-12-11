"""P3: CLI end to end on a fixture; report is self-contained with all sections."""

from __future__ import annotations

import json
import re
from datetime import timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import typer
from typer.testing import CliRunner

from mm_pnl.cli import app, parse_time, validate_address
from mm_pnl.report import mask_address

FIX = Path(__file__).parent / "fixtures"
runner = CliRunner()

SECTIONS = ["sec-header", "sec-summary", "sec-waterfall", "sec-cumulative", "sec-position",
            "sec-markout", "sec-recon"]


def test_fixture_demo_report(tmp_path):
    out = tmp_path / "demo.html"
    js = tmp_path / "out.json"
    res = runner.invoke(app, ["analyze", "--fixture", str(FIX / "trend_long_bias.json"),
                              "--out", str(out), "--json", str(js)])
    assert res.exit_code == 0, res.output
    page = out.read_text()
    for sec in SECTIONS:
        assert f'id="{sec}"' in page
    # offline: plotly.js inlined, no external scripts or stylesheets
    assert not re.search(r'<script[^>]+src=', page)
    assert not re.search(r'<link[^>]+href="http', page)
    assert "Plotly.newPlot" in page and len(page) > 1_000_000
    assert "inventory moving with (or against) the market" in page
    assert "0x5e5e…5e5e" in page and "0x5e5e5e5e5e5e5e5e5e5e" not in page
    assert "approximation" in page and "10,000" in page
    data = json.loads(js.read_text())
    assert data["skipped"] == {"spot": 1, "hip3": 2}
    assert re.fullmatch(r"-?\d+\.\d{4}", data["total"])


def test_mask_address():
    assert mask_address("0x1234567890abcdef1234567890abcdef12345678") == "0x1234…5678"


@pytest.mark.parametrize("bad", ["1234", "0x123", "0x" + "g" * 40, "0x" + "a" * 41])
def test_address_validation(bad):
    with pytest.raises(typer.BadParameter):
        validate_address(bad)


def test_time_parsed_in_user_zone():
    taipei = ZoneInfo("Asia/Taipei")
    assert parse_time("2026-12-01", taipei) == parse_time("2026-11-30T16:00:00", timezone.utc)
    assert parse_time("2026-12-01T08:00:00+00:00", taipei) == parse_time(
        "2026-12-01T08:00", timezone.utc)


def test_live_mode_requires_arguments(tmp_path):
    res = runner.invoke(app, ["analyze", "--out", str(tmp_path / "x.html")])
    assert res.exit_code != 0


def test_live_mode_second_run_uses_cache_only(tmp_path, monkeypatch):
    """Full `analyze --address` path against a fake /info server built from a fixture."""
    import httpx

    import mm_pnl.data as data_mod
    from mm_pnl.api import HyperliquidClient

    raw = json.loads((FIX / "flat_neutral.json").read_text())

    def handler(request):
        body = json.loads(request.content)
        if body["type"] == "userFillsByTime":
            rows = [f for f in raw["fills"] if body["startTime"] <= f["time"] <= body["endTime"]]
        elif body["type"] == "userFunding":
            rows = [f for f in raw["funding"]
                    if body["startTime"] <= f["time"] <= body["endTime"]]
        else:
            r = body["req"]
            rows = [c for c in raw["candles"].get(r["coin"], [])
                    if r["interval"] == "1m" and r["startTime"] <= c["t"] <= r["endTime"]]
        assert body["type"] != "exchange"
        return httpx.Response(200, json=rows)

    monkeypatch.setattr(data_mod, "HyperliquidClient",
                        lambda: HyperliquidClient(transport=httpx.MockTransport(handler)))
    args = ["analyze", "--address", "0x" + "12" * 20, "--start", "2026-11-02T00:00",
            "--end", "2026-11-02T06:00", "--tz", "UTC", "--cache", str(tmp_path / "c.db"),
            "--out", str(tmp_path / "r.html")]
    first = runner.invoke(app, args)
    assert first.exit_code == 0, first.output
    assert "API requests: 0" not in first.output
    second = runner.invoke(app, args)
    assert second.exit_code == 0, second.output
    assert "API requests: 0 (all from cache)" in second.output
    assert "capturing the spread" in second.output
