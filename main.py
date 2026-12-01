"""BTC scalp race bot: a long core that harvests the drift, plus a small
dip-scalp churn that buys the race's 20-trade guardrail as cheaply as it can.

Why this shape (measured on the frozen 24h dev window before writing this):
one-minute cbBTC returns are close to a random walk with a small upward
drift (about +2 bps per 10 minutes) and no reliable dip-bounce edge, while
one round trip costs about 15 bps even at minimum size. Pure scalping
therefore loses. The bot keeps most of its capital in a long core position
that rides the drift, and cycles one small $120 tranche on short dips only
to reach the trade count the race requires. The tranche is $120, not $100:
a $100 buy is worth only about $99.93 after fees, so a later sell of it
would fall under the $100 minimum notional and never fill.

Rules, all in integer quote units (1 USDC = 1,000,000 units):
- Core: buy 85% of equity on the first tradable bar and hold it to the end.
- Churn: buy $120 when at least 5 bars have passed since the last churn
  cycle ended and the close sits at least half a standard deviation under
  its 10-bar mean, or 8 bars have passed with no dip at all. Sell the
  tranche at +30 bps, at -30 bps, or after 8 bars, whichever comes first.
- Cash valve: if cash ever falls under $120 while no tranche is open, sell
  $120 of the core so the churn can keep cycling.
- Every order caps its slippage at 200 bps against the latest close.
- No wall clock, no network, no randomness: every decision comes from the
  bars and fills on the wire, so two runs on the same data answer alike.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

SYMBOL = "CBBTC"
CORE_FRACTION_BPS = 8500          # core buys 85% of equity on bar one
CHURN_NOTIONAL = 120_000_000     # $120 a tranche, in quote units
CHURN_EVERY = 5                  # bars to wait after a cycle ends
CHURN_HOLD = 8                   # bars before a tranche is sold anyway
CHURN_TP_BPS = 30                # take profit on the tranche
CHURN_SL_BPS = 30                # stop loss on the tranche
DIP_Z = -0.5                     # buy the dip at half a sigma under the mean
DIP_TIMEOUT = 3                  # buy anyway this many bars after CHURN_EVERY
SMA_BARS = 10                    # window for the dip mean and deviation
MAX_SLIPPAGE_BPS = 200           # cap on every order, vs the latest close
MIN_SALE_VALUE = 101_000_000     # a sale must clear the $100 minimum
TOPUP_TARGET = 102_000_000       # sale value aimed for when topping a sale up
TOPUP_CAP = 30_000_000           # most core value a top-up may add to a sale
TOPUP_CASH = 120_000_000         # cash level that triggers the cash valve
CORE_FLOOR = 300_000_000         # core value under which the valve never sells


class Scalper:
    """The strategy state. All of it is learned from the wire alone."""

    def __init__(self):
        self.closes = []
        self.core_in = False
        self.churn_qty = 0
        self.churn_entry_seq = -1
        self.churn_entry_cost = 0
        self.last_cycle_end = -10 ** 9
        self.churn_pending = False
        self._next_id = 0

    def _client_id(self, prefix):
        self._next_id += 1
        return "%s%d" % (prefix, self._next_id)

    def _qty_for_value(self, state, quote_value, close):
        """How many base units quote_value is worth at close (rounded up)."""
        sym = state.symbols[SYMBOL]
        quote_scale = state.hello["capital"]["quote_scale"]
        units = quote_value * 10 ** (sym["qty_scale"] + sym["price_scale"])
        return units // (close * 10 ** quote_scale) + 1

    def _zscore(self):
        """(close - mean) / stdev over the last SMA_BARS closes, or 0."""
        window = self.closes[-SMA_BARS:]
        if len(window) < SMA_BARS:
            return 0.0
        mean = sum(window) / SMA_BARS
        var = sum((x - mean) * (x - mean) for x in window) / SMA_BARS
        sd = math.sqrt(var)
        if sd == 0:
            return 0.0
        return (window[-1] - mean) / sd

    def _learn_fills(self, state, batch):
        """Fold this batch's fills into the strategy state."""
        for fill in batch.get("fills", []):
            cid = fill.get("client_id", "")
            status = fill.get("status")
            if cid.startswith("cb-"):
                if status == "filled":
                    qty = int(fill["qty"])
                    self.churn_qty = qty
                    self.churn_entry_seq = state.seq
                    self.churn_entry_cost = state.value(
                        SYMBOL, qty, int(fill["price"]))
                    self.churn_pending = False
                elif status == "rejected":
                    self.churn_pending = False
            elif cid.startswith("cs-"):
                if status == "filled":
                    self.churn_qty = 0
                    self.last_cycle_end = state.seq
            elif cid.startswith("core-"):
                if status == "filled":
                    self.core_in = True
                elif status == "rejected":
                    self.core_in = False

    def on_batch(self, state, batch):
        self._learn_fills(state, batch)
        fresh = {bar["symbol"] for bar in batch.get("bars", [])}
        # Record every fresh close, warm-up bars included, so the dip
        # signal already has history on the first tradable bar.
        if SYMBOL in fresh:
            close = state.close(SYMBOL)
            if close is not None:
                self.closes.append(close)
                if len(self.closes) > 64:
                    del self.closes[:-64]
        if state.warming_up:
            return []
        if SYMBOL not in fresh:
            return []
        close = state.close(SYMBOL)
        if close is None:
            return []

        held = state.positions.get(SYMBOL)
        held_qty = held.qty if held is not None else 0

        # The core: buy 85% of equity on the first tradable bar, retrying
        # on later bars until the buy fills.
        if not self.core_in:
            amount = state.equity * CORE_FRACTION_BPS // 10000
            amount = min(amount, state.cash, state.weight_room(SYMBOL))
            min_notional = int(state.hello["fees"]["min_notional_quote_units"])
            if amount >= min_notional:
                return [{
                    "side": "buy",
                    "symbol": SYMBOL,
                    "notional_quote_units": amount,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    "client_id": self._client_id("core-"),
                }]
            return []

        # Cash valve: never let cash fall under one tranche while the
        # churn is idle, or the churn would stall for the rest of the run.
        if (self.churn_qty == 0 and not self.churn_pending
                and state.cash < TOPUP_CASH):
            core_value = state.value(SYMBOL, held_qty)
            if core_value > CORE_FLOOR:
                qty = self._qty_for_value(state, TOPUP_CASH, close)
                qty = min(qty, held_qty)
                if qty > 0:
                    return [{
                        "side": "sell",
                        "symbol": SYMBOL,
                        "qty": qty,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        "client_id": self._client_id("tu-"),
                    }]

        # The churn tranche: sell at the take profit, the stop, or the
        # holding limit, whichever comes first.
        if self.churn_qty > 0:
            value_now = state.value(SYMBOL, self.churn_qty)
            cost = self.churn_entry_cost
            held_bars = state.seq - self.churn_entry_seq
            take = value_now * 10000 >= cost * (10000 + CHURN_TP_BPS)
            stop = value_now * 10000 <= cost * (10000 - CHURN_SL_BPS)
            if take or stop or held_bars >= CHURN_HOLD:
                qty = self.churn_qty
                if value_now < MIN_SALE_VALUE:
                    # Top the sale up from the core so it clears the
                    # minimum notional instead of being refused.
                    extra = self._qty_for_value(
                        state, TOPUP_TARGET - value_now, close)
                    cap = self._qty_for_value(state, TOPUP_CAP, close)
                    qty = min(held_qty, qty + min(extra, cap))
                return [{
                    "side": "sell",
                    "symbol": SYMBOL,
                    "qty": qty,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    "client_id": self._client_id("cs-"),
                }]
            return []

        # The churn tranche: buy a dip, or buy anyway once the wait plus
        # the timeout have passed, so the trade count never stalls.
        if not self.churn_pending and state.cash >= CHURN_NOTIONAL:
            since = state.seq - self.last_cycle_end
            if since >= CHURN_EVERY:
                dip = self._zscore() <= DIP_Z
                forced = since >= CHURN_EVERY + DIP_TIMEOUT
                if dip or forced:
                    self.churn_pending = True
                    return [{
                        "side": "buy",
                        "symbol": SYMBOL,
                        "notional_quote_units": CHURN_NOTIONAL,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                        "client_id": self._client_id("cb-"),
                    }]
        return []


makefun_bars.run(Scalper().on_batch)
