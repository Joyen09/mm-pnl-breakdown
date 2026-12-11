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
