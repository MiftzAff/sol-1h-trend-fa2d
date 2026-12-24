#!/usr/bin/env python3
"""Deterministic long-only hourly Solana paper bot (slow trend).

Cross-sectional score = multi-horizon momentum + EMA trend + breakout,
penalised by realised volatility. Holds the top 4 positive-score symbols,
rebalances every 6 bars, cuts losers at -8% vs cost, trims +18% winners.
No clock, no randomness: identical bars give identical orders.
"""
import json, sys, math

REBAL = 6
TOPN = 4
WEIGHTS = [0.25, 0.2, 0.16, 0.12]
FAST, SLOW = 8, 21

def main():
    hello = None
    hist = {}          # symbol -> [closes as float ratios via ints]
    ema_f, ema_s = {}, {}
    pending = None       # target list to buy next bar (after sells fill)
    cid = 0
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        if msg.get("type") == "hello":
            hello = msg
            for s in hello["symbols"]:
                hist[s["symbol"]] = []
            continue
        if msg.get("type") != "batch":
            continue
        seq = msg["seq"]
        bars = {b["symbol"]: b for b in msg.get("bars", [])}
        for sym in hist:
            b = bars.get(sym)
            if b is not None:
                c = int(b["c"])
                hist[sym].append(c)
                x = float(c)
                ema_f[sym] = x if sym not in ema_f else ema_f[sym] + (x - ema_f[sym]) * (2.0 / (FAST + 1))
                ema_s[sym] = x if sym not in ema_s else ema_s[sym] + (x - ema_s[sym]) * (2.0 / (SLOW + 1))
        acct = msg["account"]
        cash = int(acct["cash_quote_units"]); equity = int(acct["equity_quote_units"])
        pos = {p["symbol"]: p for p in acct["positions"]}
        caps = hello["caps"]; fees = hello["fees"]
        min_notional = int(fees["min_notional_quote_units"])
        max_w = caps["max_weight_bps"] / 10000.0
        warm = hello.get("warmup_bars", 0)
        orders = []

        def order(side, sym, **kw):
            nonlocal cid
            if len(orders) >= caps["max_orders_per_bar"]:
                return
            cid += 1
            o = {"side": side, "client_id": f"o{cid}", "symbol": sym, "max_slippage_bps": 300}
            o.update(kw); orders.append(o)

        def score(sym):
            h = hist[sym]
            if len(h) < 3 or h[-1] <= 0:
                return None
            def ret(k):
                return (h[-1] / h[-1-k] - 1.0) if len(h) > k and h[-1-k] > 0 else 0.0
            rets = [math.log(h[i] / h[i-1]) for i in range(max(1, len(h)-12), len(h)) if h[i-1] > 0]
            vol = math.sqrt(sum(r*r for r in rets) / len(rets)) if rets else 0.01
            trend = (ema_f[sym] / ema_s[sym] - 1.0) if sym in ema_s and ema_s[sym] > 0 else 0.0
            hi = max(h[-24:]); breakout = h[-1] / hi - 1.0 if hi > 0 else 0.0
            return (2.2*ret(3) + 1.6*ret(6) + 1.2*ret(12) + 1.0*ret(24)
                    + 3.0*trend + 0.8*breakout - 1.5*vol)

        def buys(target):
            room = caps["max_open_positions"] - len(pos)
            spendable = cash
            for i, sym in enumerate(target):
                if sym in pos or sym not in bars:
                    continue
                if room <= 0:
                    break
                w = min(WEIGHTS[min(i, len(WEIGHTS)-1)], max_w)
                amt = int(min(equity * w, spendable * 0.98))
                if amt < min_notional:
                    continue
                order("buy", sym, notional_quote_units=str(amt))
                spendable -= amt; room -= 1

        if seq >= warm:
            # risk exits every bar: stop-loss / take-profit vs cost
            exited = set()
            for sym, p in list(pos.items()):
                b = bars.get(sym)
                if b is None:
                    continue
                cost = int(p["cost_quote_units"]); qty = int(p["qty"])
                # value ratio via close vs implied entry: use equity-free check with cost and
                # current close scaled by symbol scales
                meta = next(s for s in hello["symbols"] if s["symbol"] == sym)
                val = qty * int(b["c"]) * 10**hello["capital"]["quote_scale"] // 10**(meta["qty_scale"] + meta["price_scale"])
                if cost > 0 and val < cost * 0.92:
                    order("sell", sym, qty=str(qty)); exited.add(sym)
                elif cost > 0 and val > cost * 1.18:
                    order("sell", sym, qty=str(qty // 2)); exited.add(sym)
            if pending is not None:
                buys([s for s in pending if s not in exited])
                pending = None
            elif seq == warm and not pos:
                # seed a diversified core so we track the market from bar one
                core = [s for s in ("SOL", "JITOSOL", "WETH", "RAY") if s in bars]
                buys(core[:TOPN+1])
            elif seq > warm and (seq - warm) % REBAL == 0:
                ranked = sorted((s for s in hist if score(s) is not None),
                                key=lambda s: (-score(s), s))
                keep = [s for s in ranked[:TOPN+2] if s in pos and score(s) > -0.01]
                target = keep + [s for s in ranked if s not in keep and score(s) > 0.001]
                target = target[:TOPN]
                sells = [s for s in pos if s not in target and s not in exited and s in bars]
                for sym in sells:
                    order("sell", sym, qty=str(int(pos[sym]["qty"])))
                if sells and cash < equity * 0.15:
                    pending = target
                else:
                    buys(target)
        sys.stdout.write(json.dumps({"type": "reply", "seq": seq, "orders": orders}) + "\n")
        sys.stdout.flush()

if __name__ == "__main__":
    main()
