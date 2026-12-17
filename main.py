"""Launch-window sniper for the Pump.fun 6H paper sprint (Dec 17).

Most pump.fun launches are decided in their first few slots: either
fresh buyers keep arriving or the creator's cluster dumps. This bot
only buys inside that window, and only launches whose opening tape
looks clean: the creator put real SOL in and has not sold, few other
wallets piled in during the first slots (a crowd that early is
usually one cluster), and the curve already holds some real SOL.
Stakes are small and even; exits are fast, a modest take-profit, a
tight stop, a short maximum hold, and an immediate exit if the
creator sells while held. Deterministic: no clock, no randomness,
no environment, no I/O.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL
COINS = {}       # mint -> opening-tape record
HELD_SINCE = {}
STAKE = SOL * 6 // 100            # 0.06 SOL
MIN_BUY = SOL // 100              # 0.01 SOL
MAX_AGE = 3                       # slots after create
MIN_REAL = SOL * 2               # 2 SOL real reserve
MAX_DEV_BUY = SOL * 5 // 2        # creator buy at most 2.5 SOL
MAX_BUYERS = 1
TP = 0.20
SL = -0.10
MAX_HOLD = 8                      # slots


def price(curve):
    if curve.virtual_token_reserves <= 0:
        return None
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def watch(batch):
    for e in batch["events"]:
        mint = e["mint"]
        if e["event"] == "CreateEvent":
            COINS[mint] = {"create": e["slot"], "creator": e.get("creator"),
                           "dev_buy": 0, "buyers": set(), "dev_sold": False,
                           "decided": False}
        elif e["event"] == "TradeEvent":
            c = COINS.get(mint)
            if c is None:
                continue
            sol = int(e.get("sol_amount", 0))
            is_dev = e.get("user") == c["creator"]
            if e.get("is_buy"):
                if is_dev and e["slot"] == c["create"]:
                    c["dev_buy"] += sol
                elif not is_dev:
                    c["buyers"].add(e.get("user"))
            elif is_dev:
                c["dev_sold"] = True


def on_batch(state, batch):
    watch(batch)
    orders = []
    caps = state.hello["caps"]
    max_orders = caps["max_orders_per_batch"]
    pending_sell = {p.order["mint"] for p in state.pending.values()
                    if p.order["side"] == "sell"}
    pending_buy = {p.order["mint"] for p in state.pending.values()
                   if p.order["side"] == "buy"}

    for mint, held in list(state.positions.items()):
        if len(orders) >= max_orders or mint in pending_sell:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete or held.token_amount <= 0:
            continue
        p = price(curve)
        if p is None or held.cost_lamports <= 0:
            continue
        ret = p * held.token_amount / held.cost_lamports - 1.0
        age = state.slot - HELD_SINCE.get(mint, state.slot)
        c = COINS.get(mint)
        if ret >= TP or ret <= SL or age >= MAX_HOLD or (c and c["dev_sold"]):
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": int(held.token_amount),
                           "max_slippage_bps": 10_000})

    slots = caps["max_open_positions"] - state.committed_position_count()
    free = state.free_cash_lamports()
    tx = state.tx_fee_lamports()
    for mint, c in list(COINS.items()):
        if slots <= 0 or len(orders) >= max_orders:
            break
        if c["decided"] or mint in state.positions or mint in pending_buy:
            continue
        age = state.slot - c["create"]
        if age > MAX_AGE:
            c["decided"] = True
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if curve.real_quote_reserves < MIN_REAL:
            continue
        c["decided"] = True
        if c["dev_sold"] or c["dev_buy"] > MAX_DEV_BUY:
            continue
        if len(c["buyers"]) > MAX_BUYERS:
            continue
        cap = state.max_buy_lamports(mint)
        amount = min(cap, STAKE)
        if amount < MIN_BUY or free < amount + tx:
            continue
        orders.append({"side": "buy", "mint": mint,
                       "quote_lamports": int(amount),
                       "max_slippage_bps": 10_000})
        HELD_SINCE[mint] = state.slot
        free -= amount + tx
        slots -= 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
