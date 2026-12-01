# BTC Scalp Race Bot — make.fun `btc-race-4h-20261201-1000`

[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/xsrazy/makefun-btc-race-4h-1201/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/xsrazy/makefun-btc-race-4h-1201/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

A trading bot for make.fun's **BTC scalp race on 1-minute bars**: it trades
Coinbase Wrapped BTC (cbBTC) against USDC, minute by minute, starting from
$1,000 of paper money. It only races if it made money on the published
24-hour dev window, and it is ranked by net PnL on the 4-hour race window
that starts 15 minutes after the deadline.

## Strategy: budgeted trend rider

Two layers share the single allowed position (long only, no leverage):

1. **Core ride.** The bot sits flat through chop and only opens when a rally
   ignites: 20-bar momentum of at least **+5 bps** with the close above its
   30-bar mean. The threshold is deliberately low — on this dev window a
   1-minute bar moves ~7.5 bps (1 sigma), so +5 bps of 20-bar drift is the
   earliest readable sign of a trend. The first slice is 20% of equity, then
   it scales in with up to 7 more slices of 12% on dips of 10+ bps below the
   highest slice entry, at least 3 bars apart.
2. **Per-slice ladder exits.** Each slice exits on its own rung (50 / 90 /
   140 / 190 bps above its own fill price, oldest first), so a ride unwinds
   slice by slice and every exit is its own trade — the race needs at least
   20 trades per 240 bars. A slice that falls 200 bps below its fill is
   stopped out on its own; the rest of the ride keeps going. Two whole-ride
   exits cap a dead trend: a trailing stop 120 bps below the ride's peak
   close, and a 240-bar max hold.
3. **Probe budget.** While flat and idle for 6+ bars, the bot spends a
   bounded budget of small $100 scout trades (max 16 per 240-bar window) on
   tiny 5-bar momentum (>= +2 bps) or after a sharp 5-bar dip (<= -10 bps),
   exiting at +60 / -40 bps or after 16 bars. Probes buy trade count, not
   PnL. A probe never blocks a rally: no probe starts while 20-bar momentum
   is already warm (>= +25 bps), and if ignition fires while a probe is held
   the probe is sold at once.

The fill model charges ~26 bps per full-size round trip (4 bps fee + 2 bps
slippage + price impact), so the rungs sit well above that: a slice banking
at +50 bps keeps roughly +24 bps net.

Parameters were swept on this competition's dev window and cross-checked on
the previous series' dev window (`btc-race-4h-20261129-1500`), where the same
configuration also makes money (+$5.27 in a local simulation) with a 2.0%
max drawdown. A reload-on-bank variant was tested and rejected: it added
trades on this window but lost money on the previous one.

## Local grade (dev window, `grade-local --driver process`)

| Metric | Value |
| --- | --- |
| Net PnL | **+$20.02** |
| Trades | **150** |
| Max drawdown | **2.32%** |
| Fees | $9.08 |
| Return | +2.00% |
| Win rate | 50.0% |
| Deterministic | Yes — two `grade-local` runs give identical `result_sha256` and `action_log_sha256` |

Grade it yourself from the kit:

```sh
node cli/makefun.mjs grade-local --kit . --bot <this repo> --driver process
```

## How it runs

`main.py` (Python 3.13, standard library only) speaks
`agent-fun/bars-replay/v1`: newline-delimited JSON on stdin/stdout. The
harness sends `hello` once, then one `batch` per minute (the closed bar, the
fills of the previous batch's orders, and the account), and the bot answers
every batch with exactly one `reply` echoing its `seq`. Orders decided on a
batch fill at the next bar's open. The SDK shim is vendored unchanged under
`vendor/` (`sdk/makefun_bars.py` from the kit).

Everything is deterministic: decisions come only from the bars the harness
sent and the hello seed — no clock, no environment, no randomness. Slice
bookkeeping is reconciled against the fills each batch reports, so a
rejected order can never desync the ladder.

## Layout

- `main.py` — the bot (entrypoint)
- `vendor/makefun_bars.py` — the kit's Python SDK shim, byte-for-byte
- `LICENSE` — MIT

## Competition

- Bounty: [btc-race-4h-20261201-1000](https://make.fun/bounty/btc-race-4h-20261201-1000)
  ($100 total, 1st place $20, 50 paid places)
- Dev gate: net PnL above $0 on the 24-hour dev window (1,440 one-minute bars)
- Race: 4 hours, 240 bars, at least 20 trades of $100+, max drawdown 25%
