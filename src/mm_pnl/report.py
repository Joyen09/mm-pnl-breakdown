"""Single-file HTML report (Plotly inlined, opens offline)."""

from __future__ import annotations

import html
import json
from datetime import datetime, tzinfo
from decimal import Decimal
from pathlib import Path

import plotly.graph_objects as go
from plotly.offline import get_plotlyjs
from plotly.subplots import make_subplots

from .calc import Breakdown
from .models import ZERO

Q4 = Decimal("0.0001")

# Reference palette (light): categorical slots 1-4, diverging blue/red, text inks.
C = {
    "spread": "#257de0",
    "inventory": "#f47230",
    "fees": "#00b894",
    "funding": "#f2a600",
    "pos": "#257de0",
    "neg": "#ec4647",
    "total": "#666666",
    "text": "#191919",
    "muted": "#666666",
    "grid": "#ececec",
}
LABELS = {
    "spread": "Spread capture",
    "inventory": "Inventory PnL",
    "fees": "Fees",
    "funding": "Funding",
}


def r4(x: Decimal) -> Decimal:
    return x.quantize(Q4)


def fmt(x: Decimal | None, signed: bool = True) -> str:
    if x is None:
        return "n/a"
    s = format(r4(x), ",f")
    return ("+" + s) if signed and x > 0 else s


def mask_address(addr: str) -> str:
    return f"{addr[:6]}…{addr[-4:]}" if len(addr) > 10 else addr


def fmt_time(ms: int, tz: tzinfo | None) -> str:
    return datetime.fromtimestamp(ms / 1000, tz).strftime("%Y-%m-%d %H:%M %Z")


def _layout(fig: go.Figure, height: int = 380) -> go.Figure:
    fig.update_layout(
        height=height,
        margin=dict(l=60, r=24, t=24, b=40),
        paper_bgcolor="#ffffff",
        plot_bgcolor="#ffffff",
        font=dict(family="system-ui, -apple-system, Segoe UI, sans-serif", size=13,
                  color=C["text"]),
        hovermode="x unified",
        legend=dict(orientation="h", y=1.08, x=0),
    )
    fig.update_xaxes(showgrid=False, linecolor="#cccccc", ticks="outside")
    fig.update_yaxes(gridcolor=C["grid"], zerolinecolor="#bbbbbb", zerolinewidth=1)
    return fig


def _dt(ms: int, tz: tzinfo | None) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz)


# ---------------------------------------------------------------- figures
def fig_waterfall(b: Breakdown) -> go.Figure:
    vals = [b.spread_capture, b.inventory_pnl, b.fees, b.funding]
    fig = go.Figure(go.Waterfall(
        x=[LABELS[k] for k in LABELS] + ["Total"],
        measure=["relative"] * 4 + ["total"],
        y=[float(v) for v in vals] + [float(b.total)],
        text=[fmt(v) for v in vals] + [fmt(b.total)],
        textposition="outside",
        increasing=dict(marker=dict(color=C["pos"])),
        decreasing=dict(marker=dict(color=C["neg"])),
        totals=dict(marker=dict(color=C["total"])),
        connector=dict(line=dict(color="#bbbbbb", width=1)),
        hovertemplate="%{x}: %{text} USDC<extra></extra>",
    ))
    _layout(fig)
    fig.update_layout(hovermode="closest", showlegend=False)
    fig.update_yaxes(title_text="USDC")
    return fig


def fig_cumulative(b: Breakdown, tz: tzinfo | None) -> go.Figure:
    fig = go.Figure()
    events = b.events()
    for comp in LABELS:
        xs = [_dt(b.start, tz)]
        ys = [0.0]
        acc = ZERO
        for e in events:
            if e.component != comp:
                continue
            acc += e.value
            t = _dt(e.time, tz)
            if xs[-1] == t:
                ys[-1] = float(acc)
            else:
                xs.append(t)
                ys.append(float(acc))
        xs.append(_dt(b.end, tz))
        ys.append(float(acc))
        fig.add_trace(go.Scatter(
            x=xs, y=ys, name=LABELS[comp], mode="lines", line=dict(color=C[comp], width=2),
            line_shape="hv", hovertemplate="%{y:,.4f}",
        ))
    _layout(fig, 400)
    fig.update_yaxes(title_text="Cumulative USDC")
    return fig


def fig_position(b: Breakdown, tz: tzinfo | None, max_coins: int = 4) -> list[go.Figure]:
    figs = []
    coins = sorted(b.coins, key=lambda c: c.max_notional, reverse=True)[:max_coins]
    for c in coins:
        if not c.path:
            continue
        fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.06,
                            row_heights=[0.55, 0.45],
                            subplot_titles=(f"{c.coin} mid price", f"{c.coin} position Q"))
        xs = [_dt(t, tz) for t, _, _ in c.path]
        fig.add_trace(go.Scatter(x=xs, y=[float(m) for _, m, _ in c.path], mode="lines",
                                 name="Mid", line=dict(color=C["text"], width=1.5),
                                 hovertemplate="mid %{y:,.4f}<extra></extra>"), 1, 1)
        fig.add_trace(go.Scatter(x=xs, y=[float(q) for _, _, q in c.path], mode="lines",
                                 name="Position", line=dict(color=C["spread"], width=2),
                                 line_shape="hv", fill="tozeroy",
                                 fillcolor="rgba(37,125,224,0.12)",
                                 hovertemplate="Q %{y:,.4f}<extra></extra>"), 2, 1)
        _layout(fig, 460)
        fig.update_layout(showlegend=False)
        fig.update_yaxes(title_text="USDC", row=1, col=1)
        fig.update_yaxes(title_text=c.coin, row=2, col=1)
        for ann in fig.layout.annotations:
            ann.update(font=dict(size=13, color=C["muted"]), x=0, xanchor="left")
        figs.append(fig)
    return figs


def fig_markout(b: Breakdown) -> go.Figure:
    hs = ["1m", "5m"]
    vals = [b.markout_bps(h) for h in hs]
    ys = [float(v) if v is not None else 0.0 for v in vals]
    fig = go.Figure(go.Bar(
        x=[f"+{h}" for h in hs], y=ys,
        marker=dict(color=[C["pos"] if y >= 0 else C["neg"] for y in ys]),
        text=[f"{v:+.2f} bps" if v is not None else "n/a" for v in ys],
        textposition="outside", width=0.45,
        hovertemplate="%{x}: %{y:.3f} bps<extra></extra>",
    ))
    _layout(fig, 320)
    fig.update_layout(hovermode="closest", showlegend=False)
    fig.update_yaxes(title_text="Volume-weighted markout (bps)")
    return fig


# ------------------------------------------------------------------- page
CSS = """
body{margin:0;background:#f6f6f4;color:#191919;font:15px/1.5 system-ui,-apple-system,
'Segoe UI',sans-serif}
main{max-width:1080px;margin:0 auto;padding:32px 24px 64px}
h1{font-size:26px;margin:0 0 4px}h2{font-size:18px;margin:0 0 4px}
.sub{color:#666;margin:0}
.verdict{margin:18px 0 0;padding:14px 18px;background:#fff;border-left:4px solid #257de0;
border-radius:6px;font-size:17px}
section{background:#fff;border-radius:10px;padding:20px 22px;margin-top:20px;
box-shadow:0 1px 2px rgba(0,0,0,.05)}
section .note{color:#666;font-size:13px;margin:2px 0 10px}
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}
.card{background:#fff;border-radius:10px;padding:16px 18px;box-shadow:0 1px 2px rgba(0,0,0,.05)}
.card .k{color:#666;font-size:13px;display:flex;align-items:center;gap:6px}
.card .v{font-size:24px;font-weight:600;margin-top:4px;font-variant-numeric:tabular-nums}
.card .u{color:#666;font-size:12px}
.dot{width:10px;height:10px;border-radius:2px;display:inline-block}
.row{display:grid;grid-template-columns:2fr 1fr;gap:16px;align-items:center}
.stat .v{font-size:32px;font-weight:600}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums;font-size:14px}
th,td{padding:6px 8px;border-bottom:1px solid #eee;text-align:right}
th:first-child,td:first-child{text-align:left}th{color:#666;font-weight:500}
.warn{background:#fff4e0;border:1px solid #f2a600;border-radius:6px;padding:10px 14px;margin:10px 0}
ul.limits li{margin:4px 0}
@media (max-width:760px){.cards{grid-template-columns:repeat(2,1fr)}.row{grid-template-columns:1fr}}
"""


def _card(label: str, value: Decimal, color: str | None) -> str:
    dot = f'<span class="dot" style="background:{color}"></span>' if color else ""
    return (f'<div class="card"><div class="k">{dot}{html.escape(label)}</div>'
            f'<div class="v">{fmt(value)}</div><div class="u">USDC</div></div>')


def render_html(
    b: Breakdown,
    address: str,
    tz: tzinfo | None = None,
    warnings: list[str] | None = None,
    source_note: str = "",
) -> str:
    warnings = list(warnings or [])
    rec = b.reconciliation
    figs_pos = fig_position(b, tz)

    def div(fig: go.Figure) -> str:
        return fig.to_html(full_html=False, include_plotlyjs=False,
                           config={"displaylogo": False, "responsive": True})

    period = f"{fmt_time(b.start, tz)} → {fmt_time(b.end, tz)}"
    maker = b.maker_ratio
    maker_txt = f"{float(maker) * 100:.1f}%" if maker is not None else "n/a"
    ratio = rec.diff_ratio
    ratio_txt = f"{float(ratio) * 100:+.3f}%" if ratio is not None else "n/a"
    intervals = sorted({c.candle_interval for c in b.coins}) or ["1m"]

    coin_rows = "".join(
        f"<tr><td>{html.escape(c.coin)}</td><td>{c.n_fills}</td><td>{fmt(c.spread_capture)}</td>"
        f"<td>{fmt(c.inventory_pnl)}</td><td>{fmt(c.fees)}</td><td>{fmt(c.funding)}</td>"
        f"<td>{fmt(c.total)}</td><td>{fmt(c.q0, False)}</td><td>{fmt(c.q_end, False)}</td>"
        f"<td>{fmt(c.max_abs_q, False)}</td><td>{fmt(c.max_notional, False)}</td></tr>"
        for c in b.coins
    )

    if rec.warn:
        warnings.append(
            f"Reconciliation gap is {ratio_txt} of Hyperliquid's figure (more than 1%). "
            "See the known causes below."
        )
    warn_html = "".join(f'<div class="warn">⚠ {html.escape(w)}</div>' for w in warnings)
    q0_coins = [c.coin for c in b.coins if c.q0 != 0]
    fee_mode = ("treated as already net of fees" if rec.closed_pnl_net_of_fee
                else "treated as gross (fees subtracted separately)")

    pos_html = "".join(f"<div>{div(f)}</div>" for f in figs_pos) or "<p>No fills.</p>"
    if len(b.coins) > len(figs_pos):
        pos_html += (f'<p class="note">Showing the {len(figs_pos)} coins with the largest '
                     "positions.</p>")

    parts = {
        "waterfall": div(fig_waterfall(b)),
        "cumulative": div(fig_cumulative(b, tz)),
        "markout": div(fig_markout(b)),
    }

    summary = "".join([
        _card("Total", b.total, None),
        _card("Spread capture", b.spread_capture, C["spread"]),
        _card("Inventory PnL", b.inventory_pnl, C["inventory"]),
        _card("Fees + Funding", b.fees + b.funding, None),
    ])

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MM PnL breakdown · {html.escape(mask_address(address))}</title>
<style>{CSS}</style>
<script>{get_plotlyjs()}</script></head>
<body><main>
<header id="sec-header">
<h1>Market-making PnL breakdown</h1>
<p class="sub">Address <b>{html.escape(mask_address(address))}</b> · {html.escape(period)}
· {b.n_fills} perp fills{html.escape(source_note)}</p>
<p class="verdict" id="verdict">{html.escape(b.verdict)}</p>
{warn_html}
</header>

<div class="cards" id="sec-summary" style="margin-top:20px">{summary}</div>

<section id="sec-waterfall"><h2>How the four parts add up</h2>
<p class="note">Spread capture + Inventory PnL + Fees + Funding = Total (USDC).</p>
{parts["waterfall"]}</section>

<section id="sec-cumulative"><h2>Cumulative PnL by component</h2>
<p class="note">Running total of each part over the period. Inventory PnL moves with the
price whenever a position is held.</p>
{parts["cumulative"]}</section>

<section id="sec-position"><h2>Position vs price</h2>
<p class="note">Top: approximate mid price. Bottom: position Q after each fill. A position
that keeps growing in one direction is a directional bet, not market making.</p>
{pos_html}</section>

<section id="sec-markout"><h2>Markout and maker share</h2>
<div class="row"><div>
<p class="note">Mid-price move after each fill, times the fill direction (buy +1, sell −1),
weighted by notional. Negative means price tends to move against the bot right after it
trades (adverse selection).</p>
{parts["markout"]}</div>
<div class="stat"><div class="note">Maker share of volume</div>
<div class="v">{maker_txt}</div>
<div class="note">Fills with <code>crossed=false</code>, by USDC notional.
Total volume {fmt(b.volume, False)} USDC.</div>
<div class="note" style="margin-top:14px">Largest position (notional)</div>
<div class="v" style="font-size:22px">{fmt(b.max_notional, False)} USDC</div></div>
</div></section>

<section id="sec-recon"><h2>Reconciliation, per-coin detail, method and limits</h2>
<table>
<tr><th>Hyperliquid view</th><th>USDC</th></tr>
<tr><td>Σ closedPnl</td><td>{fmt(rec.closed_pnl)}</td></tr>
<tr><td>− Σ fee {'(not subtracted: closedPnl treated as net)' if rec.closed_pnl_net_of_fee else ''}</td>
<td>{fmt(-rec.fees_paid)}</td></tr>
<tr><td>+ funding</td><td>{fmt(rec.funding)}</td></tr>
<tr><td>+ unrealized PnL at period end</td><td>{fmt(rec.unrealized_end)}</td></tr>
<tr><td><b>Hyperliquid-based total</b></td><td><b>{fmt(rec.hyperliquid_total)}</b></td></tr>
<tr><td><b>This tool's total</b></td><td><b>{fmt(rec.tool_total)}</b></td></tr>
<tr><td>Difference (tool − Hyperliquid)</td><td>{fmt(rec.diff)} ({ratio_txt})</td></tr>
</table>
<p class="note" style="margin-top:10px">Known reasons the two totals differ:
(a) a position already open at the start (Q<sub>0</sub> ≠ 0{', here: ' + html.escape(', '.join(q0_coins)) if q0_coins else ''}):
Hyperliquid prices closedPnl from the original average entry, this tool from the
start-of-period mid; the gap is about Q<sub>0</sub>·(m<sub>start</sub> − entry).
(b) closedPnl is {fee_mode}; Hyperliquid's docs do not say which is right, run
<code>mm-pnl check-closed-pnl</code> on your own address to check.
Unrealized PnL here uses the end mid, not the exchange mark price.</p>

<h2 style="margin-top:22px">Per coin</h2>
<table><tr><th>Coin</th><th>Fills</th><th>Spread</th><th>Inventory</th><th>Fees</th>
<th>Funding</th><th>Total</th><th>Q₀</th><th>Q end</th><th>Max |Q|</th><th>Max notional</th></tr>
{coin_rows}</table>

<h2 style="margin-top:22px">Method</h2>
<ul class="limits">
<li>Spread capture = Σ −q<sub>i</sub>·(p<sub>i</sub> − m<sub>i</sub>);
Inventory PnL = Q<sub>0</sub>(m<sub>1</sub> − m<sub>start</sub>) + Σ Q<sub>i</sub>(m<sub>i+1</sub> − m<sub>i</sub>) + Q<sub>N</sub>(m<sub>end</sub> − m<sub>N</sub>);
Fees = −Σ f<sub>i</sub> (maker rebates count as positive); Funding = Σ funding USDC.</li>
<li><b>The mid price is an approximation.</b> m<sub>i</sub> is interpolated linearly between
the open and close of the {', '.join(intervals)} candle containing the fill;
m<sub>start</sub> is the open of the first candle and m<sub>end</sub> the close of the
last.</li>
</ul>
<h2 style="margin-top:18px">Limitations</h2>
<ul class="limits">
<li>Hyperliquid perpetuals only. Skipped: {b.skipped_spot} spot fills (coin starting with
<code>@</code>) and {b.skipped_hip3} HIP-3 fills (coin containing <code>:</code>).</li>
<li>Hyperliquid only returns the most recent 10,000 fills of an address.</li>
<li>Hyperliquid keeps only the latest 5,000 candles per interval; older periods fall back to
coarser candles, which makes the mid less accurate.</li>
<li>A coin with funding but no fills in the period is assumed to start with no position.</li>
<li>Read-only public data. Not investment advice. Not affiliated with Hyperliquid or any
trading platform.</li>
</ul>
<p class="note">Generated by mm-pnl-breakdown on {datetime.now(tz).strftime('%Y-%m-%d %H:%M %Z')}.</p>
</section>
</main></body></html>
"""


def write_html(path: str | Path, content: str) -> None:
    Path(path).write_text(content, encoding="utf-8")


def to_dict(b: Breakdown, address: str, warnings: list[str] | None = None) -> dict:
    rec = b.reconciliation

    def d(x):
        return None if x is None else str(r4(x))

    return {
        "address": mask_address(address),
        "start_ms": b.start,
        "end_ms": b.end,
        "verdict": b.verdict,
        "total": d(b.total),
        "spread_capture": d(b.spread_capture),
        "inventory_pnl": d(b.inventory_pnl),
        "fees": d(b.fees),
        "funding": d(b.funding),
        "n_fills": b.n_fills,
        "volume": d(b.volume),
        "maker_ratio": d(b.maker_ratio),
        "markout_bps": {h: d(b.markout_bps(h)) for h in ("1m", "5m")},
        "max_notional": d(b.max_notional),
        "skipped": {"spot": b.skipped_spot, "hip3": b.skipped_hip3},
        "reconciliation": {
            "closed_pnl": d(rec.closed_pnl), "fees_paid": d(rec.fees_paid),
            "funding": d(rec.funding), "unrealized_end": d(rec.unrealized_end),
            "hyperliquid_total": d(rec.hyperliquid_total), "tool_total": d(rec.tool_total),
            "diff": d(rec.diff), "diff_ratio": d(rec.diff_ratio), "warn": rec.warn,
            "closed_pnl_net_of_fee": rec.closed_pnl_net_of_fee,
        },
        "coins": [
            {"coin": c.coin, "n_fills": c.n_fills, "spread_capture": d(c.spread_capture),
             "inventory_pnl": d(c.inventory_pnl), "fees": d(c.fees), "funding": d(c.funding),
             "total": d(c.total), "q0": d(c.q0), "q_end": d(c.q_end),
             "m_start": d(c.m_start), "m_end": d(c.m_end), "max_abs_q": d(c.max_abs_q),
             "max_notional": d(c.max_notional), "candle_interval": c.candle_interval}
            for c in b.coins
        ],
        "warnings": list(warnings or []),
    }


def write_json(path: str | Path, data: dict) -> None:
    Path(path).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
