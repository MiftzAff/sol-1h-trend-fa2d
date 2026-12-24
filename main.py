#!/usr/bin/env python3
"""Hourly Solana paper bot: per-symbol EMA trend following on 1h bars.

Reads hello and batch lines, answers each batch with one reply of
orders. A name is held only while its fast EMA sits above its slow
EMA and price is above both; at most three names at about a fifth of
equity each, long only.
"""
import json
import sys


def ema(values, span):
    if not values:
        return 0.0
    k = 2.0 / (span + 1.0)
    out = values[0]
    for v in values[1:]:
        out = v * k + out * (1.0 - k)
    return out


def main():
    price_scale = {}
    qty_scale = {}
    history = {}
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        msg = json.loads(raw)
        if msg.get("type") == "hello":
            for s in msg["symbols"]:
                price_scale[s["symbol"]] = s["price_scale"]
                qty_scale[s["symbol"]] = s["qty_scale"]
                history[s["symbol"]] = []
            continue
        if msg.get("type") == "done":
            break
        if msg.get("type") != "batch":
            continue
        seq = msg["seq"]
        for bar in msg["bars"]:
            sym = bar["symbol"]
            history.setdefault(sym, []).append(
                int(bar["c"]) / (10 ** price_scale.get(sym, 6)))
        acct = msg["account"]
        equity = int(acct["equity_quote_units"])
        cash = int(acct["cash_quote_units"])
        held = {p["symbol"]: p for p in acct["positions"]}
        strength = []
        for sym, h in history.items():
            if len(h) < 20:
                continue
            fast, slow = ema(h[-24:], 6), ema(h[-36:], 18)
            if fast > slow and h[-1] > slow:
                strength.append(((fast / slow - 1.0), sym))
        strength.sort(reverse=True)
        ranked = [sym for _, sym in strength]
        want = ranked[:3]
        # Keep a held name while it stays in the top four uptrends.
        for sym in list(held):
            if sym in ranked[:4] and sym not in want and len(want) < 4:
                want.append(sym)
        orders = []
        sold = set()
        for sym, pos in held.items():
            h = history.get(sym, [])
            broken = len(h) >= 20 and ema(h[-24:], 6) < ema(h[-36:], 18)
            if sym not in want or broken:
                orders.append({"side": "sell", "client_id": f"t{seq}-{sym}-s",
                               "symbol": sym, "qty": pos["qty"],
                               "max_slippage_bps": 80})
                sold.add(sym)
        if seq % 2 != 0:
            print(json.dumps({"type": "reply", "seq": seq,
                              "orders": orders[:16]}), flush=True)
            continue
        target = int(equity * 0.20)
        for sym in want:
            if sym in sold:
                continue
            pos = held.get(sym)
            have = 0
            if pos and history[sym]:
                have = int(int(pos["qty"]) / (10 ** qty_scale.get(sym, 6))
                           * history[sym][-1] * 1_000_000)
            need = target - have
            if need > equity * 0.04 and need > 1_000_000:
                spend = min(need, int(cash * 0.98))
                if spend > 1_000_000:
                    orders.append({
                        "side": "buy", "client_id": f"t{seq}-{sym}-b",
                        "symbol": sym,
                        "notional_quote_units": str(spend),
                        "max_slippage_bps": 80})
                    cash -= spend
        print(json.dumps({"type": "reply", "seq": seq,
                          "orders": orders[:16]}), flush=True)


if __name__ == "__main__":
    main()
