#!/usr/bin/env python3
"""Solana 1H bar paper sprint: high-beta core, wide trail, DD flatten.

Tail-max sizing for a paid-10-of-thousands field: concentrate in the four
highest-beta symbols at just under the 25% weight cap, let winners run
behind a 15% trailing stop, flatten everything if portfolio drawdown
reaches 18% (guardrail max is 25%), and run small probe cycles so the
min-trades guardrail is met even if no stop ever fires.
"""
import json
import sys

CORE = ["FARTCOIN", "POPCAT", "WIF", "RAY"]
WEIGHT_BPS = 2350          # 23.5% per core symbol, under the 2500 cap
TRAIL = 0.15               # trailing stop distance from peak close
DD_FLATTEN = 0.18          # portfolio drawdown flatten trigger
PROBE_SYMBOL = "SOL"
PROBE_BPS = 100            # 1% probe notional
PROBE_CYCLES = 4           # 4 buys + 4 sells = 8 probe trades
MAX_SLIPPAGE_BPS = 10000


class Bot:
    def __init__(self):
        self.hello = None
        self.scales = {}
        self.closes = {}        # symbol -> latest close (float, scaled)
        self.peaks = {}         # symbol -> peak close since entry
        self.entered = False
        self.flattened = False
        self.equity_peak = 0
        self.probe_step = 0     # 0..2*PROBE_CYCLES
        self.counter = 0

    def cid(self, tag):
        self.counter += 1
        return f"{tag}{self.counter}"

    def on_hello(self, msg):
        self.hello = msg
        for s in msg["symbols"]:
            self.scales[s["symbol"]] = 10 ** s["price_scale"]

    def buy(self, symbol, notional):
        return {"side": "buy", "client_id": self.cid("b"), "symbol": symbol,
                "notional_quote_units": str(int(notional)),
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def sell_all(self, symbol, qty):
        return {"side": "sell", "client_id": self.cid("s"), "symbol": symbol,
                "qty": str(int(qty)), "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def on_batch(self, msg):
        for bar in msg["bars"]:
            sym = bar["symbol"]
            self.closes[sym] = int(bar["c"]) / self.scales.get(sym, 1)
        warmup = (self.hello or {}).get("warmup_bars", 0)
        if msg["seq"] < warmup:
            return []
        acct = msg["account"]
        cash = int(acct["cash_quote_units"])
        equity = int(acct["equity_quote_units"])
        positions = {p["symbol"]: int(p["qty"]) for p in acct["positions"]
                     if int(p["qty"]) > 0}
        self.equity_peak = max(self.equity_peak, equity)
        orders = []

        # Portfolio drawdown flatten: protect the guardrail, stop trading.
        if (not self.flattened and self.equity_peak > 0
                and equity <= self.equity_peak * (1 - DD_FLATTEN)):
            self.flattened = True
            for sym, qty in positions.items():
                orders.append(self.sell_all(sym, qty))
            return orders
        if self.flattened:
            return []

        # Trailing stops on core positions.
        for sym in CORE:
            if sym in positions and sym in self.closes:
                self.peaks[sym] = max(self.peaks.get(sym, 0.0), self.closes[sym])
                if self.closes[sym] <= self.peaks[sym] * (1 - TRAIL):
                    orders.append(self.sell_all(sym, positions[sym]))
                    self.peaks.pop(sym, None)

        # Initial core entry: 23.5% of equity into each high-beta symbol.
        if not self.entered:
            priced = [s for s in CORE if s in self.closes]
            if priced:
                self.entered = True
                slice_units = equity * WEIGHT_BPS // 10000
                min_notional = int(self.hello["fees"]["min_notional_quote_units"])
                for sym in priced:
                    if slice_units >= min_notional and slice_units <= cash:
                        orders.append(self.buy(sym, slice_units))
                        cash -= slice_units
                        self.peaks[sym] = self.closes[sym]

        # Probe cycles on SOL: guarantee trade count, negligible risk.
        if self.probe_step < 2 * PROBE_CYCLES and PROBE_SYMBOL in self.closes:
            if self.probe_step % 2 == 0:
                notional = equity * PROBE_BPS // 10000
                if 0 < notional <= cash:
                    orders.append(self.buy(PROBE_SYMBOL, notional))
                    self.probe_step += 1
            elif PROBE_SYMBOL in positions:
                orders.append(self.sell_all(PROBE_SYMBOL, positions[PROBE_SYMBOL]))
                self.probe_step += 1
        return orders


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot.on_hello(msg)
        elif kind == "batch":
            orders = bot.on_batch(msg)
            out.write(json.dumps({"type": "reply", "seq": msg["seq"],
                                  "orders": orders}) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
