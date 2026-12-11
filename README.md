# mm-pnl-breakdown

See where your market-making bot's PnL actually comes from: spread, inventory, fees, or funding.

## Why

Market-making dashboards usually show one realized PnL number. That number does not
say *how* the money was made. A bot that quotes both sides should earn by buying a
little below the mid price and selling a little above it. But many bots also run a
long or short bias and hold inventory for a while. When price moves in the direction
of that inventory, the bot looks profitable even if its quoting earned nothing; when
price turns, the same inventory gives it all back.

`mm-pnl-breakdown` reads an address's public Hyperliquid fills, funding payments and
candles, and splits the PnL into four parts:

| Part | Question it answers |
|---|---|
| **Spread capture** | Did the bot buy below mid and sell above mid? (skill) |
| **Inventory PnL** | How much did the position it was holding gain or lose as price moved? (direction / luck) |
| **Fees** | Trading fees paid (maker rebates count as positive) |
| **Funding** | Perp funding received or paid |

It writes a single HTML report you can open offline, and optionally a JSON file.

## Screenshot

Report for the synthetic `trend_long_bias` fixture: the bot captured a small spread,
but almost all of the PnL came from a long position built up while price rose.

![Demo report](docs/demo-report.png)

## How it works

Each coin is computed separately, then summed. For fill *i*: price `p_i`, signed size
`q_i` (buy `+sz`, sell `-sz`), mid price at the fill `m_i`, fee `f_i`. `Q_0` is the
position at the start of the period (the first fill's `startPosition`, 0 if there are no
fills), `Q_i` the position after fill *i*, and `m_start` / `m_end` the mid at the start
and end of the period.

```
spread_capture = Σ −q_i · (p_i − m_i)
inventory_pnl  = Q_0·(m_1 − m_start) + Σ Q_i·(m_{i+1} − m_i) + Q_N·(m_end − m_N)
fees           = −Σ f_i
funding        = Σ funding USDC (that coin only)
total          = spread_capture + inventory_pnl + fees + funding
```

`spread_capture + inventory_pnl` always equals the trading PnL valued at mid,
`Σ −q_i·p_i + Q_N·m_end − Q_0·m_start` (this identity is tested).

**The mid price is an approximation.** Hyperliquid does not publish historical order-book
mids, so `m_i` is interpolated linearly between the open and close of the 1-minute
candle that contains the fill. `m_start` is the open of the first candle and `m_end` the
close of the last one. Hyperliquid only keeps the latest 5,000 candles per interval
(about 3.5 days of 1m candles); for older periods the tool falls back to 5m, 15m, 1h…
candles and says so in the report.

The report also shows:

- **Maker share**: notional volume of `crossed=false` fills / total notional.
- **Markout**: mid-price move 1 and 5 minutes after each fill, times the fill direction
  (+1 buy, −1 sell), notional-weighted, in bps. Negative means the price tends to move
  against the bot right after it trades.
- **Largest position**: max |Q| and its USDC notional.
- **A one-line verdict** based on the size of the four parts.
- **Reconciliation** against Hyperliquid's own numbers:
  `Σ closedPnl − Σ fee + funding + unrealized PnL at the end`, with the gap and a warning
  if it is over 1%.

## Quickstart

Requires Python 3.11+.

```bash
git clone https://github.com/Joyen09/mm-pnl-breakdown.git
cd mm-pnl-breakdown
pip install -e ".[dev]"        # or: uv pip install -e ".[dev]"

# Demo on synthetic data (no network needed)
mm-pnl analyze --fixture tests/fixtures/trend_long_bias.json --out demo.html

# Your own address (read-only, no keys)
mm-pnl analyze --address 0xYOUR_ADDRESS --start 2026-12-01 --end 2026-12-08 \
  --out report.html --json report.json
```

Options:

- `--coin BTC` only one perp coin.
- `--tz Asia/Taipei` time zone for `--start` / `--end` (default: your computer's).
  A bare date means midnight; `--end` is exclusive.
- Results are cached in `~/.mm-pnl/cache.db` (change with `--cache`, skip with
  `--no-cache`). Running the same address and period again makes no API requests.
- `--closed-pnl-net-of-fee` if `closedPnl` already has fees taken off (see below).

Check how `closedPnl` treats fees on your own fills:

```bash
mm-pnl check-closed-pnl --address 0xYOUR_ADDRESS --start 2026-12-01 --end 2026-12-08
```

It compares `closedPnl` on closing fills with `(price − entry) × size`, with and without
the fee, and tells you which one matches.

Run the tests: `pytest -q`. Regenerate the fixtures: `python scripts/make_fixtures.py`.

## Limitations

- Hyperliquid perpetuals only. Spot (`@…`) and HIP-3 (`dex:COIN`) fills are skipped and
  counted in the report.
- Hyperliquid only returns an address's most recent 10,000 fills. If the period has more,
  the tool warns and prints the time span actually covered.
- The mid price comes from 1-minute candles (coarser for old periods), not the order book.
- A position opened before the period is valued from the start-of-period mid, so the
  reconciliation with Hyperliquid's `closedPnl` differs by about `Q_0·(m_start − entry)`.
- Not investment advice.

## Not affiliated

Not affiliated with Hyperliquid or any trading platform. The tool only calls the public,
read-only `POST https://api.hyperliquid.xyz/info` endpoint. It never asks for or stores
private keys, API wallets or seed phrases, and never places orders.

## License

MIT, see [LICENSE](LICENSE).
