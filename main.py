"""Budgeted trend rider for make.fun's BTC scalp race (agent-fun/bars-replay/v1).

Strategy: "trade budget + core trend rider", built from scratch for the
1-minute cbBTC/USDC replay. Two layers share the single allowed position:

1. CORE RIDE (the money). The bot sits flat through chop and only opens
   when a rally ignites: the 20-bar momentum is at least +5 bps AND the
   close is above its 30-bar mean. The threshold is deliberately low:
   on this dev window a 1-minute bar moves ~7.5 bps (1 sigma), so a
   +5 bps 20-bar drift is the earliest readable sign of a trend, and
   waiting for a bigger confirmation (+40 bps, as an earlier draft did)
   missed most legs. The first slice is 20% of equity, then it scales
   in with up to 7 more slices of 12% on dips of 10+ bps below the
   highest slice entry, at least 3 bars apart.

   Each slice exits on its own rung (50 / 90 / 140 / 190 bps above its
   own fill price, oldest slice first), so a ride unwinds slice by
   slice and every exit is its own trade: the race needs at least 20
   trades per 240 bars, and a ride that banks as one lump would starve
   the count. A slice that falls 200 bps below its fill is stopped out
   on its own; the rest of the ride keeps going. Two whole-ride exits
   cap the downside of a dead trend: a trailing stop 120 bps below the
   ride's peak close, and a 240-bar max hold.

   The fill model charges ~26 bps per full-size round trip, so the
   rungs are set well above that: a slice that banks at +50 bps keeps
   roughly +24 bps net, and later slices keep more.

2. PROBE BUDGET (the guardrail). The race needs at least 20 trades
   per 240 bars, so a flat bot would be disqualified even with a good
   PnL. While flat and idle for 6+ bars, the bot spends a bounded
   budget of small $100 scout trades (max 16 per 240-bar window) on
   tiny 5-bar momentum (>= +2 bps) or after a sharp 5-bar dip
   (<= -10 bps, a mean-reversion scout), exiting at +60 / -40 bps or
   after 16 bars. Probes are deliberately near-breakeven: they buy
   trade count, not PnL. A probe never blocks a rally: no probe starts
   while 20-bar momentum is already warm (>= +25 bps), and if ignition
   fires while a probe is held the probe is sold at once so the ride
   can enter next bar.

Calibration: parameters were swept on this competition's dev window
and cross-checked on the previous series' dev window
(btc-race-4h-20261129-1500), where the same configuration also makes
money (+$5.27 local sim) with a 2.0% max drawdown. The reload-on-bank
variant was tested and rejected: it added trades on this window but
lost money on the previous one, so it is not in this file.

Everything is deterministic: decisions come only from the bars the
harness sent and the hello seed; no clock, no environment, no
randomness. Slice bookkeeping is reconciled against the fills each
batch reports, so a rejected order can never desync the ladder.
Fill / decided bar times are millisecond timestamps in the protocol,
never bar indexes; this bot only ever uses the batch seq as its bar
index.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# --- core ride ---
IGNITE_MOM20_BPS = 5       # 20-bar momentum that declares a rally
IGNITE_SPAN = 20            # bars of momentum for ignition
SMA_BARS = 30               # close must sit above this mean to ignite
FIRST_SLICE_BPS = 2000      # first slice: 20% of equity
ADD_SLICE_BPS = 1200        # later slices: 12% of equity
MAX_SLICES = 8
ADD_DIP_BPS = 10            # add a slice 10+ bps below the highest entry
ADD_COOLDOWN_BARS = 3
TP_LADDER_BPS = (50, 90, 140, 190)  # per-slice rung, oldest slice first
STOP_BPS = 200              # per-slice stop, bps below its fill price
TRAIL_BPS = 120             # whole-ride trailing stop off the peak close
MAX_HOLD_BARS = 240

# --- probe budget (trade-count insurance, flat only) ---
PROBE_NOTIONAL = 100_000_000  # $100, the minimum notional
PROBE_TP_BPS = 60
PROBE_SL_BPS = 40
PROBE_HOLD_BARS = 16
PROBE_IDLE_BARS = 6
PROBE_MAX_PER_WINDOW = 16
PROBE_MOM5_BPS = 2
PROBE_DIP_MOM5_BPS = 10  # dip-scout trigger: buy after a 10+ bps 5-bar drop
PROBE_BLOCK_MOM20_BPS = 25  # no new probe while 20-bar momentum is warm
WINDOW_BARS = 240

MAX_SLIPPAGE_BPS = 100      # 1% past the latest close, both sides


class Slice:
    """One filled buy, tracked by its exact fill price and quantity."""

    __slots__ = ("qty", "price", "kind")

    def __init__(self, qty, price, kind):
        self.qty = qty
        self.price = price
        self.kind = kind


class Rider:
    """All bot state, rebuilt from bars and fills only."""

    def __init__(self):
        self.closes = []          # CBBTC closes, in bar order
        self.slices = []          # filled buys, FIFO (oldest first)
        self.pending = {}         # client_id -> ("buy", kind) | ("sell", slice)
        self.last_fill_bar = -10 ** 9
        self.last_add_bar = -10 ** 9
        self.entry_bar = 0        # bar of the first slice of the current ride
        self.peak_close = 0       # highest close since the ride began
        self.probe_entry_bar = 0
        self.probe_open = False
        self.window = -1
        self.probes_this_window = 0
        self.min_notional = PROBE_NOTIONAL

    # -- fills: the only source of truth about what we hold --
    def reconcile(self, state, batch):
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                self.pending.pop(fill.get("client_id"), None)
                continue
            # NB: fill_bar / decided_bar are millisecond timestamps, NOT
            # bar indexes. The fill is delivered in this batch, so this
            # batch's seq IS the fill's bar index.
            self.last_fill_bar = state.seq
            wanted = self.pending.pop(fill.get("client_id"), None)
            if wanted is None:
                continue
            if wanted[0] == "buy":
                self.slices.append(
                    Slice(int(fill["qty"]), int(fill["price"]), wanted[1])
                )
                if wanted[1] == "probe":
                    self.probe_open = True
                    self.probe_entry_bar = state.seq
            else:  # a sell filled: drop the slice it targeted
                target = wanted[1]
                if target in self.slices:
                    self.slices.remove(target)
                if self.probe_open:
                    self.probe_open = False
        # If the account says flat, no slice can still be open.
        held = state.positions.get(SYMBOL)
        if held is None or held.qty == 0:
            self.slices = []
            self.probe_open = False

    # -- indicators, floats over closes only (deterministic per run) --
    def momentum_bps(self, span):
        if len(self.closes) <= span:
            return None
        now = self.closes[-1]
        then = self.closes[-1 - span]
        return (now - then) * 10000.0 / then

    def sma(self, span):
        if len(self.closes) < span:
            return None
        return sum(self.closes[-span:]) / span

    def gain_bps(self, entry_price, close):
        return (close - entry_price) * 10000.0 / entry_price


RIDER = Rider()


def _buy(state, notional, kind):
    cid = state.client_id()
    RIDER.pending[cid] = ("buy", kind)
    return {
        "side": "buy",
        "client_id": cid,
        "symbol": SYMBOL,
        "notional_quote_units": int(notional),
        "max_slippage_bps": MAX_SLIPPAGE_BPS,
    }


def _sell_slice(state, slc):
    cid = state.client_id()
    RIDER.pending[cid] = ("sell", slc)
    return {
        "side": "sell",
        "client_id": cid,
        "symbol": SYMBOL,
        "qty": int(slc.qty),
        "max_slippage_bps": MAX_SLIPPAGE_BPS,
    }


def _sell_all(state):
    held = state.positions.get(SYMBOL)
    if held is None or held.qty == 0:
        return None
    cid = state.client_id()
    RIDER.pending[cid] = ("sell", None)
    return {
        "side": "sell",
        "client_id": cid,
        "symbol": SYMBOL,
        "qty": int(held.qty),
        "max_slippage_bps": MAX_SLIPPAGE_BPS,
    }


def on_batch(state, batch):
    RIDER.reconcile(state, batch)
    if state.warming_up:
        return []
    bars = [b for b in batch.get("bars", []) if b.get("symbol") == SYMBOL]
    if not bars:
        return []  # no fresh bar: nothing to decide on
    bar = bars[-1]
    close = int(bar["c"])
    RIDER.closes.append(close)
    RIDER.min_notional = int(state.hello["fees"]["min_notional_quote_units"])

    # Probe budget window: 240-bar blocks by batch seq.
    window = state.seq // WINDOW_BARS
    if window != RIDER.window:
        RIDER.window = window
        RIDER.probes_this_window = 0

    held = state.positions.get(SYMBOL)
    holding = held is not None and held.qty > 0

    # Ignition is computed up front: a rally outranks a probe hold.
    mom20 = RIDER.momentum_bps(IGNITE_SPAN)
    mean30 = RIDER.sma(SMA_BARS)
    igniting = (
        len(RIDER.closes) > SMA_BARS
        and mom20 is not None
        and mom20 >= IGNITE_MOM20_BPS
        and mean30 is not None
        and close > mean30
    )

    if holding:
        # --- exits: oldest qualifying slice first (ladder order) ---
        if RIDER.probe_open:
            # A rally ignition while scouting: dump the probe at once so
            # the core ride can enter on the next bar instead of waiting
            # out the probe's hold (a probe once blocked a whole ride).
            if igniting:
                return [_sell_all(state)]
            entry = RIDER.slices[0].price if RIDER.slices else close
            gain = RIDER.gain_bps(entry, close)
            if (
                gain >= PROBE_TP_BPS
                or gain <= -PROBE_SL_BPS
                or state.seq - RIDER.probe_entry_bar >= PROBE_HOLD_BARS
            ):
                return [_sell_all(state)]
            return []
        if state.seq - RIDER.entry_bar >= MAX_HOLD_BARS:
            return [_sell_all(state)]
        # Peak tracking + trailing exit: a ride whose trend has died
        # frees the slot for the next ignition instead of sitting
        # through the chop until MAX_HOLD.
        if close > RIDER.peak_close:
            RIDER.peak_close = close
        if RIDER.peak_close:
            trail = (RIDER.peak_close - close) * 10000.0 / RIDER.peak_close
            if trail >= TRAIL_BPS:
                return [_sell_all(state)]
        # Per-slice ladder exits: a slice that reaches its rung is sold
        # on its own, so a ride unwinds slice by slice and each exit is
        # its own trade (trade-count insurance for the race guardrail),
        # while the remaining slices keep riding the trend. A stopped
        # slice is sold on its own too; the rest of the ride keeps going.
        orders = []
        for index, slc in enumerate(list(RIDER.slices)):
            gain = RIDER.gain_bps(slc.price, close)
            rung = TP_LADDER_BPS[min(index, len(TP_LADDER_BPS) - 1)]
            if gain >= rung:
                orders.append(_sell_slice(state, slc))
            elif gain <= -STOP_BPS:
                orders.append(_sell_slice(state, slc))
        if orders:
            return orders
        # --- scale in on dips while the ride is alive ---
        if (
            len(RIDER.slices) < MAX_SLICES
            and state.seq - RIDER.last_add_bar >= ADD_COOLDOWN_BARS
            and RIDER.slices
        ):
            top = max(s.price for s in RIDER.slices)
            dip = (top - close) * 10000.0 / top
            if dip >= ADD_DIP_BPS:
                amount = state.equity * ADD_SLICE_BPS // 10000
                if amount >= RIDER.min_notional and amount <= state.cash:
                    RIDER.last_add_bar = state.seq
                    return [_buy(state, amount, "core")]
        return []

    # --- flat: core ignition first ---
    if igniting:
        amount = state.equity * FIRST_SLICE_BPS // 10000
        if amount >= RIDER.min_notional and amount <= state.cash:
            RIDER.last_add_bar = state.seq
            RIDER.entry_bar = state.seq
            RIDER.peak_close = close
            return [_buy(state, amount, "core")]

    # --- flat and idle: spend probe budget on a tiny scout ---
    # Never scout when a rally may be brewing (20-bar momentum already
    # warm): keep the slot free so ignition can fire the next bar.
    mom5 = RIDER.momentum_bps(5)
    if (
        RIDER.probes_this_window < PROBE_MAX_PER_WINDOW
        and state.seq - RIDER.last_fill_bar >= PROBE_IDLE_BARS
        and mom5 is not None
        and (mom5 >= PROBE_MOM5_BPS or mom5 <= -PROBE_DIP_MOM5_BPS)
        and (mom20 is None or mom20 < PROBE_BLOCK_MOM20_BPS)
        and PROBE_NOTIONAL >= RIDER.min_notional
        and PROBE_NOTIONAL <= state.cash
    ):
        RIDER.probes_this_window += 1
        RIDER.last_add_bar = state.seq
        RIDER.entry_bar = state.seq
        return [_buy(state, PROBE_NOTIONAL, "probe")]
    return []


makefun_bars.run(on_batch)
