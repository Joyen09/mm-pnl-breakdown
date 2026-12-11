"""`mm-pnl` command line."""

from __future__ import annotations

import re
from datetime import datetime, timezone, tzinfo
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import typer

from .calc import MidCurve, analyze as run_analysis, check_closed_pnl_convention, split_perp
from .report import fmt, render_html, to_dict, write_html, write_json

app = typer.Typer(add_completion=False, help="Break market-making PnL on Hyperliquid into "
                  "spread capture, inventory, fees and funding. Read-only; no keys needed.")

ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")


def validate_address(addr: str) -> str:
    if not ADDRESS_RE.match(addr or ""):
        raise typer.BadParameter("address must start with 0x and be 42 characters long")
    return addr.lower()


def user_tz(name: Optional[str]) -> tzinfo:
    if name:
        return ZoneInfo(name)
    return datetime.now().astimezone().tzinfo or timezone.utc


def parse_time(s: str, tz: tzinfo) -> int:
    """Date or ISO datetime in the user's time zone -> UTC milliseconds."""
    try:
        dt = datetime.fromisoformat(s)
    except ValueError as exc:
        raise typer.BadParameter(f"cannot parse time {s!r}; use YYYY-MM-DD or ISO 8601") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return int(dt.astimezone(timezone.utc).timestamp() * 1000)


def fmt_ms(ms: int, tz: tzinfo) -> str:
    return datetime.fromtimestamp(ms / 1000, tz).isoformat(timespec="seconds")


@app.command()
def analyze(
    address: Optional[str] = typer.Option(None, help="0x address (42 characters)."),
    start: Optional[str] = typer.Option(None, help="Start, YYYY-MM-DD or ISO time, in --tz."),
    end: Optional[str] = typer.Option(
        None, help="End (exclusive), YYYY-MM-DD or ISO time, in --tz."),
    coin: Optional[str] = typer.Option(None, help="Only this perp coin, e.g. BTC."),
    out: Path = typer.Option(Path("report.html"), help="HTML report path."),
    json_out: Optional[Path] = typer.Option(None, "--json", help="Also write JSON here."),
    fixture: Optional[Path] = typer.Option(None, help="Run on a synthetic fixture file."),
    tz: Optional[str] = typer.Option(None, help="IANA time zone, e.g. Asia/Taipei. "
                                     "Default: this computer's."),
    cache: Optional[Path] = typer.Option(None, help="SQLite cache path "
                                         "(default ~/.mm-pnl/cache.db)."),
    no_cache: bool = typer.Option(False, help="Do not read or write the cache."),
    closed_pnl_net_of_fee: bool = typer.Option(
        False, help="Treat closedPnl as already net of fees in the reconciliation."),
) -> None:
    """Analyze an address over a period (or a fixture) and write the report."""
    zone = user_tz(tz)
    warnings: list[str] = []
    source_note = ""
    if fixture:
        from .fixture import load_fixture

        fx = load_fixture(fixture)
        addr, s_ms, e_ms = fx.address, fx.start, fx.end
        fills, funding, curves, intervals = fx.fills, fx.funding, fx.curves, fx.intervals
        if fx.meta.get("synthetic"):
            source_note = " · synthetic demo data"
    else:
        if not (address and start and end):
            raise typer.BadParameter("--address, --start and --end are required "
                                     "(or use --fixture)")
        addr = validate_address(address)
        s_ms, e_ms = parse_time(start, zone), parse_time(end, zone)
        if e_ms <= s_ms:
            raise typer.BadParameter("--end must be after --start")
        fills, funding, curves, intervals = _fetch(addr, s_ms, e_ms, coin, cache, no_cache,
                                                   zone, warnings)

    b = run_analysis(fills, funding, curves, s_ms, e_ms, coin=coin,
                     closed_pnl_net_of_fee=closed_pnl_net_of_fee, intervals=intervals)
    for w in warnings:
        typer.secho(f"warning: {w}", fg=typer.colors.YELLOW, err=True)
    write_html(out, render_html(b, addr, zone if not fixture else timezone.utc, warnings,
                                source_note))
    if json_out:
        write_json(json_out, to_dict(b, addr, warnings))

    typer.echo(f"Total           {fmt(b.total):>16} USDC")
    typer.echo(f"Spread capture  {fmt(b.spread_capture):>16}")
    typer.echo(f"Inventory PnL   {fmt(b.inventory_pnl):>16}")
    typer.echo(f"Fees            {fmt(b.fees):>16}")
    typer.echo(f"Funding         {fmt(b.funding):>16}")
    typer.echo(b.verdict)
    if b.reconciliation.warn:
        typer.secho("warning: reconciliation with Hyperliquid's closedPnl differs by more "
                    "than 1%; see the report.", fg=typer.colors.YELLOW, err=True)
    typer.echo(f"Report: {out}" + (f"  JSON: {json_out}" if json_out else ""))


def _fetch(addr, s_ms, e_ms, coin, cache_path, no_cache, zone, warnings):
    from .cache import Cache
    from .data import FILL_HISTORY_LIMIT, HyperliquidData
    from .models import is_perp

    data = HyperliquidData(cache=None if no_cache else Cache(cache_path))
    fills = data.fills(addr, s_ms, e_ms - 1)
    funding = data.funding(addr, s_ms, e_ms - 1)
    if len(fills) >= FILL_HISTORY_LIMIT:
        warnings.append(
            f"{len(fills)} fills returned: Hyperliquid only serves the latest "
            f"{FILL_HISTORY_LIMIT}, so older fills in this period are missing. Fills "
            f"actually covered: {fmt_ms(fills[0].time, zone)} to {fmt_ms(fills[-1].time, zone)}."
        )
    perp, _, _ = split_perp(fills)
    coins = {f.coin for f in perp} | {e.delta.coin for e in funding if is_perp(e.delta.coin)}
    if coin:
        coins &= {coin}
    curves, intervals = {}, {}
    for c in sorted(coins):
        series = data.candles(c, s_ms, e_ms + 6 * 60_000)
        if not series.candles:
            warnings.append(f"No candles for {c}; it is left out.")
            continue
        curves[c] = MidCurve(series.candles)
        intervals[c] = series.interval
        if series.interval != "1m":
            warnings.append(f"{c}: 1m candles no longer cover this period; used "
                            f"{series.interval} candles, so the mid is rougher.")
    if data.client.calls:
        typer.echo(f"API requests: {data.client.calls}", err=True)
    else:
        typer.echo("API requests: 0 (all from cache)", err=True)
    return fills, funding, curves, intervals


@app.command("check-closed-pnl")
def check_closed_pnl(
    address: str = typer.Option(..., help="0x address with closing fills."),
    start: str = typer.Option(..., help="Start, YYYY-MM-DD or ISO time."),
    end: str = typer.Option(..., help="End, YYYY-MM-DD or ISO time."),
    tz: Optional[str] = typer.Option(None),
    cache: Optional[Path] = typer.Option(None),
) -> None:
    """Check on real fills whether closedPnl already has the fee taken off."""
    from .cache import Cache
    from .data import HyperliquidData

    zone = user_tz(tz)
    addr = validate_address(address)
    data = HyperliquidData(cache=Cache(cache))
    fills = data.fills(addr, parse_time(start, zone), parse_time(end, zone) - 1)
    res = check_closed_pnl_convention(fills)
    typer.echo(f"closing fills checked: {res['checked']}, match gross: {res['match_gross']}, "
               f"match net: {res['match_net']}")
    typer.echo(res["conclusion"])
    if "net" in res["conclusion"] and "NOT" not in res["conclusion"]:
        typer.echo("Use --closed-pnl-net-of-fee with `mm-pnl analyze`.")


if __name__ == "__main__":
    app()
