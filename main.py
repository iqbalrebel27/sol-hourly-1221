#!/usr/bin/env python3
"""Tidegate — hourly SOL/USDC paper-trading bot (generic per-asset).

Protocol: agent-fun/bars-replay/v1 NDJSON over stdin/stdout.
Causal, deterministic, stdlib only; no network, clock, or randomness.

Idea: one tide score per asset blends EMA trend, vol-normalised
momentum (6/12/24 bars) and RSI position. The score maps to a tiered
target exposure (near-full in a confirmed uptrend so buy-and-hold can
be beaten, mostly cash in a downtrend). Hysteresis plus a rebalance
band and order spacing keep chop from bleeding fees. A volatility gate
trims size when hourly vol spikes, hard/trailing stops and a portfolio
drawdown guard cap the left tail, and a pacer guarantees the minimum
trade count with small partial adjustments late in the window.
"""
import json
import math
import sys

BAND = 0.13            # rebalance only beyond 13% of equity
SPACING = 2            # bars between orders in one symbol
MIN_HOLD = 5
HARD_STOP = -0.07
TRAIL_STOP = -0.07
TIERS = [(-0.60, 0.99), (-1.20, 0.90), (-2.00, 0.45),
         (-2.55, 0.15)]  # (score floor, exposure); below last = cash


def _num(x, default=0.0):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return default
    return default if math.isnan(v) or math.isinf(v) else v


def _ret(c, n):
    return c[-1] / c[-1 - n] - 1.0 if len(c) > n and c[-1 - n] > 0 else 0.0


def _ema(c, n):
    if not c:
        return 0.0
    k, e = 2.0 / (n + 1.0), c[0]
    for x in c[1:]:
        e += k * (x - e)
    return e


def _vol(c, n=16):
    seg = c[-(n + 1):]
    rs = [math.log(seg[i] / seg[i - 1]) for i in range(1, len(seg))
          if seg[i] > 0 and seg[i - 1] > 0]
    if len(rs) < 4:
        return 0.008
    m = sum(rs) / len(rs)
    return max(math.sqrt(sum((r - m) ** 2 for r in rs) / len(rs)), 0.0015)


def _rsi(c, n=14):
    if len(c) <= n:
        return 50.0
    g = sum(max(c[i] - c[i - 1], 0.0) for i in range(len(c) - n, len(c)))
    l = sum(max(c[i - 1] - c[i], 0.0) for i in range(len(c) - n, len(c)))
    if l <= 0:
        return 100.0 if g > 0 else 50.0
    return 100.0 - 100.0 / (1.0 + g / l)


class Bot:
    def __init__(self):
        self.symbols, self.price_scale, self.qty_scale = [], {}, {}
        self.quote_scale = 6
        self.history = {}
        self.seq, self.counter, self.fills_seen = -1, 0, 0
        self.last_order, self.entry_bar, self.peak = {}, {}, {}
        self.cooldown_until, self.tier = {}, {}
        self.peak_equity, self.flat_until = 0.0, -1

    def on_hello(self, msg):
        self.quote_scale = int(_num(msg.get("quote_scale"), 6)) or 6
        cap = msg.get("capital") or {}
        if isinstance(cap, dict):
            self.quote_scale = int(_num(cap.get("quote_scale"),
                                         self.quote_scale)) or self.quote_scale
        for s in msg.get("symbols") or []:
            if isinstance(s, dict):
                name = s.get("symbol") or s.get("name")
                if not name:
                    continue
                self.symbols.append(name)
                self.price_scale[name] = int(_num(s.get("price_scale"), 6)) or 6
                self.qty_scale[name] = int(_num(s.get("qty_scale"), 6)) or 6
            elif isinstance(s, str):
                self.symbols.append(s)
                self.price_scale[s] = self.qty_scale[s] = 6
        for bar in msg.get("warmup_bars") or []:
            self._ingest(bar)

    def _ingest(self, bar):
        if not isinstance(bar, dict) or not bar.get("symbol"):
            return
        sym = bar["symbol"]
        if sym not in self.history:
            self.history[sym] = []
            if sym not in self.symbols:
                self.symbols.append(sym)
                self.price_scale.setdefault(sym, 6)
                self.qty_scale.setdefault(sym, 6)
        close = _num(bar.get("c")) / (10 ** self.price_scale.get(sym, 6))
        if close > 0:
            self.history[sym].append(close)
            del self.history[sym][:-400]

    def _score(self, c):
        """Tide score: >~1 strong uptrend, <-0.9 downtrend."""
        if len(c) < 4:
            return 0.0
        vol = _vol(c)
        mom = 0.40 * _ret(c, 6) + 0.35 * _ret(c, 12) + 0.25 * _ret(c, 24)
        e8, e21 = _ema(c, 8), _ema(c, 21)
        gap = (e8 - e21) / e21 if e21 > 0 else 0.0
        above = (c[-1] / e21 - 1.0) if e21 > 0 else 0.0
        rsi = _rsi(c)
        rsi_term = (rsi - 50.0) / 50.0
        if rsi > 78:            # overbought: fade the chase
            rsi_term -= (rsi - 78) / 40.0
        if rsi < 30 and _ret(c, 2) > -0.006:
            rsi_term += 0.35    # washed-out and stabilising: dip bid
        score = (mom / (vol * 7.0) + gap / (vol * 2.2)
                 + 0.6 * above / (vol * 4.0) + 0.45 * rsi_term)
        if vol > 0.022:         # volatility gate
            score -= (vol - 0.022) * 18.0
        return score

    def _exposure(self, sym, score):
        """Tiered exposure with hysteresis around tier boundaries."""
        idx = len(TIERS)
        for i, (floor, _) in enumerate(TIERS):
            if score >= floor:
                idx = i
                break
        prev = self.tier.get(sym)
        if prev is not None and abs(idx - prev) == 1:
            # require clearing the boundary by a margin to switch tier
            boundary = TIERS[min(idx, prev)][0]
            if abs(score - boundary) < 0.12:
                idx = prev
        self.tier[sym] = idx
        return TIERS[idx][1] if idx < len(TIERS) else 0.0

    def on_batch(self, msg):
        seq = int(_num(msg.get("seq"), self.seq + 1))
        self.seq = seq
        for bar in msg.get("bars") or []:
            self._ingest(bar)
        self.fills_seen += len(msg.get("fills") or [])
        account = msg.get("account") or {}
        q = 10 ** self.quote_scale
        cash = _num(account.get("cash_quote_units")) / q
        equity = _num(account.get("equity_quote_units")) / q
        positions = {}
        for p in account.get("positions") or []:
            if isinstance(p, dict) and p.get("symbol"):
                qty = _num(p.get("qty")) / (10 ** self.qty_scale.get(p["symbol"], 6))
                if qty > 0:
                    positions[p["symbol"]] = (qty, _num(p.get("cost_quote_units")) / q)
        if equity <= 0:
            equity = cash + sum(c for _, c in positions.values())
        if equity <= 0 or not self.symbols:
            return {"type": "reply", "seq": seq, "orders": []}
        self.peak_equity = max(self.peak_equity, equity)
        dd = 1.0 - equity / self.peak_equity if self.peak_equity else 0.0
        if dd > 0.12:
            self.flat_until = max(self.flat_until, seq + 8)
        guard = 0.0 if seq <= self.flat_until else (0.5 if dd > 0.07 else 1.0)

        for sym in list(self.entry_bar):
            if sym not in positions:
                del self.entry_bar[sym]
                self.peak.pop(sym, None)
        for sym in positions:
            c = self.history.get(sym) or []
            if sym not in self.entry_bar:
                self.entry_bar[sym] = seq
                self.peak[sym] = c[-1] if c else 0.0
            elif c:
                self.peak[sym] = max(self.peak.get(sym, 0.0), c[-1])

        n = len(self.symbols)
        cap = 0.99 if n == 1 else min(0.24, 0.97 / max(n - 3, 1)) if n > 4 else 0.97 / n
        scores = {s: self._score(self.history.get(s) or []) for s in self.symbols}
        # rank-weighted targets: strongest assets get the exposure first
        ranked = sorted(self.symbols, key=lambda s: (-scores[s], s))
        budget = guard * (sum(self._exposure(s, scores[s]) for s in self.symbols) / n)
        targets, left = {}, budget
        for s in ranked:
            want = min(cap, self._exposure(s, scores[s]) * guard / n * (1.6 if n > 1 else 1.0))
            take = min(want, left)
            if take > 0.01:
                targets[s] = take
                left -= take
        current = {}
        for sym, (qty, cost) in positions.items():
            c = self.history.get(sym) or []
            current[sym] = (qty * c[-1] if c else cost) / equity

        orders = []

        def spacing_ok(s):
            return seq - self.last_order.get(s, -99) >= SPACING

        def sell(sym, frac=1.0):
            units = int(positions[sym][0] * frac * (10 ** self.qty_scale.get(sym, 6)))
            if units <= 0:
                return False
            self.counter += 1
            orders.append({"side": "sell", "client_id": "tg%d" % self.counter,
                           "symbol": sym, "qty": str(units),
                           "max_slippage_bps": 60})
            self.last_order[sym] = seq
            return True

        def buy(sym, notional):
            if int(notional * q) < 1000000:
                return False
            self.counter += 1
            orders.append({"side": "buy", "client_id": "tg%d" % self.counter,
                           "symbol": sym,
                           "notional_quote_units": str(int(notional * q)),
                           "max_slippage_bps": 60})
            self.last_order[sym] = seq
            return True

        sold = set()
        for sym in sorted(positions):
            c = self.history.get(sym) or []
            if not c or not spacing_ok(sym):
                continue
            qty, cost = positions[sym]
            pnl = qty * c[-1] / cost - 1.0 if cost > 0 else 0.0
            peak = self.peak.get(sym, c[-1])
            trail = c[-1] / peak - 1.0 if peak > 0 else 0.0
            held = seq - self.entry_bar.get(sym, seq)
            if pnl <= HARD_STOP or guard == 0.0 or (
                    held >= MIN_HOLD and pnl > 0.04 and trail <= TRAIL_STOP):
                if sell(sym):
                    sold.add(sym)
                    self.cooldown_until[sym] = seq + 4
                    self.tier.pop(sym, None)

        cash_left = cash
        for sym in sorted(set(targets) | set(current),
                          key=lambda s: (-abs(targets.get(s, 0.0) - current.get(s, 0.0)), s)):
            if len(orders) >= 12 or sym in sold or not spacing_ok(sym):
                continue
            if seq < self.cooldown_until.get(sym, -1):
                continue
            diff = targets.get(sym, 0.0) - current.get(sym, 0.0)
            if abs(diff) < (0.04 if diff > 0 and targets.get(sym, 0) >= 0.9 else BAND):
                continue
            if diff > 0:
                notional = min(diff * equity, cash_left * 0.98)
                if notional >= 25.0 and buy(sym, notional):
                    cash_left -= notional
            elif sym in positions:
                if seq - self.entry_bar.get(sym, seq) < MIN_HOLD and targets.get(sym, 0.0) > 0:
                    continue
                frac = min(1.0, -diff / max(current.get(sym, 0.0), 1e-9))
                if frac * current.get(sym, 0.0) * equity >= 25.0:
                    sell(sym, frac)

        # pacer: guarantee >=8 trades with small alternating adjustments
        if not orders and seq >= 38 and self.fills_seen < 9:
            best = ranked[0]
            if (seq - self.last_order.get(best, -99) >= 3
                    and seq >= self.cooldown_until.get(best, -1)):
                if self.fills_seen % 2 == 1 and best in positions \
                        and current.get(best, 0) > 0.15:
                    sell(best, 0.08)
                elif cash_left > 120.0:
                    buy(best, min(700.0, cash_left * 0.8))
        if not orders and seq >= 56 and self.fills_seen < 8 and cash_left > 60.0:
            if spacing_ok(ranked[0]):
                buy(ranked[0], min(300.0, cash_left * 0.5))
        return {"type": "reply", "seq": seq, "orders": orders[:16]}


def main():
    bot, out = Bot(), sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        if msg.get("type") == "hello":
            bot.on_hello(msg)
        elif msg.get("type") == "batch":
            out.write(json.dumps(bot.on_batch(msg), separators=(",", ":")) + "\n")
            out.flush()
        elif msg.get("type") == "done":
            break


if __name__ == "__main__":
    main()
