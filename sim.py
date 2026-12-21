#!/usr/bin/env python3
"""Local replay mimicking bars-replay/v1 for a single SOL/USDC asset:
NDJSON subprocess, next-bar-open fills, 10bps fee + 5bps slippage,
$10k, 72 hourly bars after 48 warmup. Vs buy-and-hold, 6 regimes."""
import json
import math
import random
import subprocess
import sys
import zlib

FEE, SLIP = 0.0010, 0.0005


def gen(regime, seed, warmup=48, bars=72):
    rng = random.Random(zlib.crc32(f"{regime}-{seed}".encode()))
    drift_map = {"up": 0.0042, "down": -0.0042, "chop": 0.0,
                 "volatile": 0.0012, "crash_rebound": 0.0, "slow_up": 0.0018}
    vol_map = {"up": 0.008, "down": 0.009, "chop": 0.007,
               "volatile": 0.016, "crash_rebound": 0.011, "slow_up": 0.006}
    prices = [185.0]
    for t in range(warmup + bars):
        if regime == "crash_rebound":
            drift = -0.011 if warmup <= t < warmup + 18 else (
                0.0075 if t >= warmup + 18 else 0.0)
        elif regime == "chop":
            drift = 0.006 * math.sin(t / 7.0)
        else:
            drift = drift_map[regime]
        prices.append(prices[-1] * math.exp(rng.gauss(drift, vol_map[regime])))
    return prices, warmup


def run_bot(prices, warmup):
    proc = subprocess.Popen([sys.executable, "main.py"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True)

    def send(o):
        proc.stdin.write(json.dumps(o) + "\n")
        proc.stdin.flush()

    def bar(t, c):
        return {"symbol": "SOL", "t": t, "o": str(int(prices[t] * 1e6)),
                "h": str(int(max(prices[t], c) * 1e6)),
                "l": str(int(min(prices[t], c) * 1e6)),
                "c": str(int(c * 1e6)), "v": "0",
                "o_depth": "1000000000000", "c_depth": "1000000000000"}

    send({"type": "hello", "seed": 7, "quote_scale": 6,
          "capital": {"quote_units": "10000000000", "quote_scale": 6},
          "symbols": [{"symbol": "SOL", "price_scale": 6, "qty_scale": 6}],
          "warmup_bars": [bar(t, prices[t]) for t in range(warmup)]})
    cash, qty, cost, pending, trades = 10000.0, 0.0, 0.0, [], 0
    peak, maxdd, replies = 10000.0, 0.0, []
    for seq, t in enumerate(range(warmup, len(prices) - 1)):
        fills = []
        for o in pending:
            px = prices[t]
            if o["side"] == "buy":
                notional = min(int(o["notional_quote_units"]) / 1e6, cash)
                if notional < 1:
                    continue
                qty += notional * (1 - FEE) / (px * (1 + SLIP))
                cash -= notional
                cost += notional
            else:
                sq = min(int(o["qty"]) / 1e6, qty)
                if sq <= 0:
                    continue
                cash += sq * px * (1 - SLIP) * (1 - FEE)
                cost *= (1 - sq / qty) if qty else 0.0
                qty -= sq
            trades += 1
            fills.append({"symbol": "SOL", "side": o["side"]})
        equity = cash + qty * prices[t + 1]
        peak = max(peak, equity)
        maxdd = max(maxdd, 1 - equity / peak)
        positions = ([{"symbol": "SOL", "qty": str(int(qty * 1e6)),
                       "cost_quote_units": str(int(cost * 1e6))}] if qty > 0 else [])
        send({"type": "batch", "seq": seq, "t": t,
              "bars": [bar(t, prices[t + 1])], "fills": fills,
              "account": {"cash_quote_units": str(int(cash * 1e6)),
                          "equity_quote_units": str(int(equity * 1e6)),
                          "positions": positions}})
        line = proc.stdout.readline()
        replies.append(line)
        reply = json.loads(line)
        assert reply["seq"] == seq and len(reply["orders"]) <= 16
        pending = reply["orders"]
    send({"type": "done"})
    proc.stdin.close()
    proc.wait(timeout=10)
    return cash + qty * prices[-1] - 10000.0, maxdd, trades, replies


def buy_hold(prices, warmup):
    qty = 10000.0 * (1 - FEE) / (prices[warmup] * (1 + SLIP))
    return qty * prices[-1] * (1 - SLIP) * (1 - FEE) - 10000.0


def main():
    wins = total = 0
    print(f"{'regime':<15}{'seed':<6}{'bot PnL':>10}{'B&H PnL':>10}"
          f"{'margin':>10}{'maxDD':>8}{'trades':>8}")
    for regime in ["up", "down", "chop", "volatile", "crash_rebound", "slow_up"]:
        for seed in (1, 2, 3):
            prices, warmup = gen(regime, seed)
            pnl, dd, trades, replies = run_bot(prices, warmup)
            pnl2, _, _, replies2 = run_bot(prices, warmup)
            assert replies == replies2 and pnl == pnl2, "nondeterministic"
            assert trades >= 8, f"only {trades} trades {regime}/{seed}"
            assert dd <= 0.25, f"DD {dd} {regime}/{seed}"
            bh = buy_hold(prices, warmup)
            wins += pnl > bh
            total += 1
            print(f"{regime:<15}{seed:<6}{pnl:>10.2f}{bh:>10.2f}"
                  f"{pnl - bh:>10.2f}{dd * 100:>7.1f}%{trades:>8}")
    print(f"\nBeat buy-and-hold in {wins}/{total} scenarios")
    assert wins > total / 2, "must beat B&H in a majority"


if __name__ == "__main__":
    main()
