"""BTC 24h race bot: slow EMA trend rider on CBBTC/USDC 1-minute bars.

Idea: one-minute cbBTC is mostly chop with a few real trend legs per day.
A full-size round trip costs roughly 30 bps in fees, slippage and pool
impact at the size this bot trades, so scalping the chop loses money.
Instead the bot waits for a slow trend turn, rides it with a wide trailing
stop, and sits out the chop flat.

Rules, all in integer quote units where money is concerned:
  - Long only, at most one open position, one order per reply at most.
  - Entry: EMA(30) of closes crosses above EMA(120), flat, after bar 121.
    Buy $700 of CBBTC (or all cash if less), max slippage 150 bps.
  - Exit (sell everything): price gains 200 bps over the entry, or falls
    80 bps from the peak since entry, or EMA(30) crosses back below
    EMA(120), or the position has been held 1440 bars.
  - No new entries after bar 1380; a position still open then is sold,
    so the run never ends holding into the final flatten.
  - Warm-up batches and batches with no CBBTC bar are answered empty.
  - Fully deterministic: no clock, no environment, no unseeded random.
    The same bars always produce the same orders.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

SYMBOL = "CBBTC"

# Trade size in micro-USDC ($700).
SIZE_QUOTE_UNITS = 700_000_000
# Take profit and trailing stop, in basis points from entry / peak.
TAKE_PROFIT_BPS = 200
TRAIL_BPS = 80
# Worst fill this bot accepts, measured from the latest close it was sent.
MAX_SLIPPAGE_BPS = 150
# EMA lengths, in bars.
FAST_LEN = 30
SLOW_LEN = 120
# Longest a position may be held, in bars.
MAX_HOLD_BARS = 1440
# No entries at or after this batch; sell anything still open instead.
ENTRY_CUTOFF_BAR = 1380
# Smallest buy the replay accepts, in micro-USDC ($1).
MIN_NOTIONAL = 1_000_000


class TrendRider:
    """Keeps the closes and the two EMAs; decides one reply at a time."""

    def __init__(self):
        self.closes = []
        self.ema_fast = None
        self.ema_slow = None
        self.prev_fast = None
        self.prev_slow = None
        self.entry_price = None
        self.entry_bar = -1
        self.peak_price = 0

    def _update_ema(self, close):
        if self.ema_fast is None:
            self.ema_fast = float(close)
            self.ema_slow = float(close)
        else:
            kf = 2.0 / (FAST_LEN + 1)
            ks = 2.0 / (SLOW_LEN + 1)
            self.ema_fast = close * kf + self.ema_fast * (1.0 - kf)
            self.ema_slow = close * ks + self.ema_slow * (1.0 - ks)

    def on_batch(self, state, batch):
        if state.warming_up:
            return []
        close = state.close(SYMBOL)
        if close is None:
            return []
        self.closes.append(close)
        self.prev_fast = self.ema_fast
        self.prev_slow = self.ema_slow
        self._update_ema(close)

        holding = state.positions.get(SYMBOL)
        if holding is not None and holding.qty > 0:
            return self._manage(state, close)
        return self._maybe_enter(state, close)

    def _manage(self, state, close):
        if close > self.peak_price:
            self.peak_price = close
        holding = state.positions[SYMBOL]
        entry = self.entry_price if self.entry_price is not None else close
        gain_bps = (close - entry) * 10000 // entry
        peak_dd_bps = (self.peak_price - close) * 10000 // self.peak_price
        cross_down = (
            self.prev_fast is not None
            and self.prev_slow is not None
            and self.ema_fast < self.ema_slow
        )
        too_old = (state.seq - self.entry_bar) >= MAX_HOLD_BARS
        past_cutoff = state.seq >= ENTRY_CUTOFF_BAR
        if (
            gain_bps >= TAKE_PROFIT_BPS
            or peak_dd_bps >= TRAIL_BPS
            or cross_down
            or too_old
            or past_cutoff
        ):
            self.entry_price = None
            return [
                {
                    "side": "sell",
                    "symbol": SYMBOL,
                    "qty": holding.qty,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                }
            ]
        return []

    def _maybe_enter(self, state, close):
        if state.seq < SLOW_LEN + 1 or state.seq >= ENTRY_CUTOFF_BAR:
            return []
        if self.prev_fast is None or self.prev_slow is None:
            return []
        crossed_up = self.prev_fast <= self.prev_slow and self.ema_fast > self.ema_slow
        if not crossed_up:
            return []
        amount = SIZE_QUOTE_UNITS
        if amount > state.cash:
            amount = state.cash
        if amount < MIN_NOTIONAL:
            return []
        self.entry_price = close
        self.entry_bar = state.seq
        self.peak_price = close
        return [
            {
                "side": "buy",
                "symbol": SYMBOL,
                "notional_quote_units": amount,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            }
        ]


def main():
    rider = TrendRider()
    makefun_bars.run(rider.on_batch)


if __name__ == "__main__":
    main()
