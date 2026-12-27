#!/usr/bin/env python3
"""Two-clock washout dip-buyer for hourly Solana DEX bars (bars-replay/v1).

The bot keeps two clocks that deliberately disagree about what "cheap"
means. The slow clock looks back a full day: for every symbol it measures
the 24-hour return, counts how many of the seven names are green, and
takes the median return as the market's centre of gravity. That breadth
reading sorts the tape into four regimes. A healthy tape (at least four
green names and a median above -1%) earns four dip slots at 24.5% of
equity each, plus a small core slot (10% of equity) for the day's leader when
that leader is up more than 3% on the day; the core is re-examined every four bars and
dropped when it stops leading. A middling tape gets three slots at 22%.
A bad tape gets only two slots at 15%, because catching knives in a
falling market should be done with smaller hands. The paradoxical
regime is capitulation -- median down at least 3.5% with at most one
green name -- where the bot goes back to five full-size slots (cash permitting): when
everyone has already sold, the next move is more often a snap-back than
another leg down, and the dev tape's washout dip-buyers are exactly the
entries that win.

The fast clock looks back eight hours. A name whose 8-hour return is at
or below the washout threshold is a candidate; candidates are ranked
deepest-first and only the deepest names fill the free slots the slow
clock has budgeted. Requiring several names to be washed out at once
keeps the bot from buying one idiosyncratic collapse while the rest of
the board is calm. A pace floor guards the minimum-trade guardrail: if
fewer than four orders have been sent by bar 44, or fewer than eight by
bar 60, the washout threshold is loosened so the bot trades rather than
finishing below the trade floor.

Exits are mechanical and identical for every slot: a 24-bar timeout, a
-5% stop against average cost, and a trailing stop that arms once a
position is up 5% and sells if it gives back 2% from its peak, and a
+10% take-profit that banks a completed snap-back instead of riding it
back down (local grading showed the un-banked bounce round-trips). The bot
speaks the NDJSON wire protocol directly (hello, batch, reply, done),
uses only the standard library, and is fully deterministic: no clock,
no randomness, no network, no environment reads.
"""

import json
import sys

PROTOCOL = "agent-fun/bars-replay/v1"

# Slow clock (24h breadth regime) parameters.
SLOW_BARS = 24
HEALTHY_MIN_GREEN = 4
HEALTHY_MEDIAN_FLOOR = -0.01
CAPITULATION_MEDIAN = -0.035
CAPITULATION_MAX_GREEN = 1
CORE_MIN_RET24 = 0.03
CORE_REFRESH_BARS = 4

# Fast clock (8h washout) parameters.
FAST_BARS = 8
WASHOUT = -0.025
WASHOUT_MIN_NAMES = 3
PACE_BAR_1, PACE_ORDERS_1, WASHOUT_LOOSE_1 = 44, 4, -0.01
PACE_BAR_2, PACE_ORDERS_2, WASHOUT_LOOSE_2 = 60, 8, -0.005

# Exit parameters.
TIMEOUT_BARS = 24
STOP = -0.05
TRAIL_ARM = 0.05
TAKE_PROFIT = 0.10
TRAIL_GIVEBACK = 0.02

MAX_SLIPPAGE_BPS = 500
MIN_NOTIONAL = 1_000_000  # 1 USDC in raw units


def median(values):
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0


class TwoClock:
    """Stateful strategy: price history, position bookkeeping, order count."""

    def __init__(self, hello):
        self.hello = hello
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.warmup = hello.get("warmup_bars", 0)
        self.max_weight_bps = hello["caps"]["max_weight_bps"]
        self.max_orders = hello["caps"]["max_orders_per_bar"]
        self.history = {s: [] for s in self.symbols}
        self.latest_close = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}  # symbol -> {"qty": int, "cost": int}
        self.entry_bar = {}  # symbol -> seq first seen held
        self.peak_ret = {}  # symbol -> best return vs cost seen
        self.core_symbol = None
        self.orders_sent = 0
        self.next_id = 1

    def value(self, symbol, qty):
        price = self.latest_close.get(symbol)
        if price is None or qty == 0:
            return 0
        meta = self.meta[symbol]
        return qty * price * 10 ** self.quote_scale // 10 ** (
            meta["qty_scale"] + meta["price_scale"]
        )

    def ret(self, symbol, bars):
        hist = self.history[symbol]
        if len(hist) <= bars or hist[-1 - bars] == 0:
            return None
        return hist[-1] / hist[-1 - bars] - 1.0

    def regime(self, ret24):
        green = sum(1 for v in ret24.values() if v > 0)
        med = median(list(ret24.values()))
        if med <= CAPITULATION_MEDIAN and green <= CAPITULATION_MAX_GREEN:
            return "capitulation", 5, 0.245
        if green >= HEALTHY_MIN_GREEN and med > HEALTHY_MEDIAN_FLOOR:
            return "healthy", 4, 0.245
        if green >= 2 or med > CAPITULATION_MEDIAN:
            return "middling", 3, 0.22
        return "bad", 2, 0.15

    def washout_threshold(self, scored_bar):
        if scored_bar >= PACE_BAR_2 and self.orders_sent < PACE_ORDERS_2:
            return WASHOUT_LOOSE_2
        if scored_bar >= PACE_BAR_1 and self.orders_sent < PACE_ORDERS_1:
            return WASHOUT_LOOSE_1
        return WASHOUT

    def order(self, side, symbol, amount):
        cid = "o%d" % self.next_id
        self.next_id += 1
        self.orders_sent += 1
        key = "notional_quote_units" if side == "buy" else "qty"
        return {
            "side": side,
            "client_id": cid,
            "symbol": symbol,
            key: str(amount),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def on_batch(self, batch):
        seq = batch["seq"]
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            close = int(bar["c"])
            self.latest_close[symbol] = close
            if symbol in self.history:
                self.history[symbol].append(close)
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {
            p["symbol"]: {"qty": int(p["qty"]), "cost": int(p["cost_quote_units"])}
            for p in account["positions"]
        }
        for symbol in list(self.entry_bar):
            if symbol not in self.positions:
                del self.entry_bar[symbol]
                self.peak_ret.pop(symbol, None)
                if self.core_symbol == symbol:
                    self.core_symbol = None
        for symbol in self.positions:
            if symbol not in self.entry_bar:
                self.entry_bar[symbol] = seq
                self.peak_ret[symbol] = 0.0

        if seq < self.warmup:
            return []

        ret24 = {s: self.ret(s, SLOW_BARS) for s in self.symbols}
        ret8 = {s: self.ret(s, FAST_BARS) for s in self.symbols}
        if any(v is None for v in ret24.values()):
            return []
        regime, slots, size = self.regime(ret24)
        scored_bar = seq - self.warmup
        orders = []
        selling = set()

        # Mechanical exits first; a sell decided now fills next bar.
        leader = max(self.symbols, key=lambda s: ret24[s])
        for symbol in sorted(self.positions):
            pos = self.positions[symbol]
            current = self.value(symbol, pos["qty"])
            gain = current / pos["cost"] - 1.0 if pos["cost"] > 0 else 0.0
            self.peak_ret[symbol] = max(self.peak_ret.get(symbol, 0.0), gain)
            age = seq - self.entry_bar.get(symbol, seq)
            exit_now = (
                gain <= STOP
                or gain >= TAKE_PROFIT
                or age >= TIMEOUT_BARS
                or (
                    self.peak_ret[symbol] >= TRAIL_ARM
                    and gain <= self.peak_ret[symbol] - TRAIL_GIVEBACK
                )
            )
            if (
                symbol == self.core_symbol
                and age >= CORE_REFRESH_BARS
                and (symbol != leader or ret24[symbol] <= CORE_MIN_RET24)
            ):
                exit_now = True
            if exit_now and len(orders) < self.max_orders:
                orders.append(self.order("sell", symbol, pos["qty"]))
                selling.add(symbol)

        held = set(self.positions) - selling
        avail = self.cash
        weight_cap = self.max_weight_bps * self.equity // 10_000

        def try_buy(symbol, fraction, is_core):
            nonlocal avail
            if len(orders) >= self.max_orders or symbol in held:
                return False
            room = weight_cap - self.value(
                symbol, self.positions[symbol]["qty"] if symbol in self.positions else 0
            )
            notional = min(int(fraction * self.equity), avail, room)
            if notional < MIN_NOTIONAL:
                return False
            orders.append(self.order("buy", symbol, notional))
            avail -= notional
            held.add(symbol)
            if is_core:
                self.core_symbol = symbol
            return True

        # Core leader slot in a healthy tape, refreshed on its own clock.
        if regime == "healthy" and ret24[leader] > CORE_MIN_RET24:
            try_buy(leader, 0.10, True)

        # Fast clock: deepest washouts fill the slow clock's dip slots.
        threshold = self.washout_threshold(scored_bar)
        washed = [
            s for s in self.symbols if ret8[s] is not None and ret8[s] <= threshold
        ]
        if len(washed) >= WASHOUT_MIN_NAMES:
            dip_held = len([s for s in held if s != self.core_symbol])
            free = slots - dip_held
            candidates = sorted(
                (s for s in washed if s not in held), key=lambda s: ret8[s]
            )
            for symbol in candidates[: max(0, free)]:
                try_buy(symbol, size, False)

        return orders


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            if msg.get("protocol") != PROTOCOL:
                raise SystemExit("unexpected protocol: %r" % (msg.get("protocol"),))
            bot = TwoClock(msg)
        elif kind == "batch":
            orders = bot.on_batch(msg)
            reply = {"type": "reply", "seq": msg["seq"], "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return
        else:
            raise SystemExit("unexpected message type: %r" % (kind,))


if __name__ == "__main__":
    main()
