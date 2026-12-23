"""Causal washout / trend-rider for the solana-bars-1h paper sprint.

Idea in one breath: capitulation bars that get reclaimed are the cheapest
entries this universe offers, and a slow EMA gate keeps us riding the
recovery instead of catching the knife.  Everything is point-in-time:
decisions on bar k use bars up to k only, fills happen at k+1 open.

Risk shape:
  * position size scales inversely with realised hourly volatility,
  * a rebalance only fires when the expected edge clears a 0.6%
    friction hurdle plus the modelled pool impact,
  * an equity drawdown brake halves exposure past 8% and flattens
    past 15%, with a 24-bar cooldown before re-entry.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

FAST, SLOW = 12, 48          # EMA spans (hours)
VOL_SPAN = 24                # realised-vol lookback (hours)
FRICTION = 0.012             # expected-edge hurdle (>0.6% friction) before turnover
BASE_W = 0.12                # base target weight per name before vol scaling
MAX_W = 0.34                 # hard per-name cap, inside the harness weight cap
REBAL_BAND = 0.035           # ignore target drift smaller than this
SLIP_BPS = 350               # max_slippage_bps we are willing to pay


class Track:
    """Per-symbol causal history: closes, EMAs, returns, entry bookkeeping."""

    __slots__ = ("closes", "ema_f", "ema_s", "rets", "peak_since_entry", "held_bars")

    def __init__(self):
        self.closes = []
        self.ema_f = None
        self.ema_s = None
        self.rets = []
        self.peak_since_entry = 0.0
        self.held_bars = 0

    def push(self, close):
        if self.closes:
            self.rets.append(math.log(close / self.closes[-1]))
            self.rets = self.rets[-VOL_SPAN:]
        self.closes.append(close)
        self.closes = self.closes[-(SLOW + 8):]
        kf, ks = 2.0 / (FAST + 1), 2.0 / (SLOW + 1)
        self.ema_f = close if self.ema_f is None else self.ema_f + kf * (close - self.ema_f)
        self.ema_s = close if self.ema_s is None else self.ema_s + ks * (close - self.ema_s)

    def vol(self):
        if len(self.rets) < 6:
            return 0.02
        mean = sum(self.rets) / len(self.rets)
        var = sum((r - mean) ** 2 for r in self.rets) / len(self.rets)
        return max(math.sqrt(var), 0.002)

    def momentum(self, span=12):
        if len(self.closes) <= span:
            return 0.0
        return math.log(self.closes[-1] / self.closes[-1 - span])


tracks = {}
peak_equity = None
cooldown_until = -1


def washout_reclaim(track, bar, scale):
    """Capitulation then reclaim: a violent down bar whose close is taken
    back within the next two bars.  Returns an edge estimate or 0."""
    if len(track.closes) < 8:
        return 0.0
    vol = track.vol()
    last_ret = track.rets[-1] if track.rets else 0.0
    prev_ret = track.rets[-2] if len(track.rets) > 1 else 0.0
    open_px = int(bar["o"]) / scale
    low_px = int(bar["l"]) / scale
    close_px = track.closes[-1]
    capitulated = prev_ret < -2.2 * vol or last_ret < -3.0 * vol
    reclaimed = last_ret > 0.8 * vol and close_px > open_px
    wicked = low_px > 0 and (close_px - low_px) / low_px > 1.5 * vol and close_px > open_px
    if capitulated and (reclaimed or wicked):
        return min(abs(prev_ret) + abs(last_ret), 0.08)
    return 0.0


def target_weight(track, edge):
    """Volatility-scaled weight: quiet names carry more, wild names less."""
    scale = min(max(0.018 / track.vol(), 0.35), 1.6)
    boost = 1.0 + min(edge * 6.0, 0.6)
    return min(BASE_W * scale * boost, MAX_W)


def on_batch(state, batch):
    global peak_equity, cooldown_until
    bars = {b["symbol"]: b for b in batch.get("bars", [])}
    for sym, bar in bars.items():
        meta = state.symbols.get(sym)
        if meta is None:
            continue
        track = tracks.setdefault(sym, Track())
        track.push(int(bar["c"]) / (10 ** meta["price_scale"]))
    if state.warming_up():
        return []

    equity = max(state.equity, 1)
    peak_equity = equity if peak_equity is None else max(peak_equity, equity)
    drawdown = 1.0 - equity / peak_equity
    if drawdown > 0.15:
        cooldown_until = state.seq + 24
        peak_equity = equity
    brake = 0.0 if state.seq < cooldown_until else (0.5 if drawdown > 0.08 else 1.0)

    orders = []
    for sym in sorted(bars):
        track = tracks[sym]
        meta = state.symbols[sym]
        scale = 10 ** meta["price_scale"]
        close_px = track.closes[-1]
        held = state.positions.get(sym)
        held_qty = held.qty if held else 0
        held_val = state.value(sym, held_qty) if held_qty else 0
        held_w = held_val / equity
        if held_qty:
            track.held_bars += 1
            track.peak_since_entry = max(track.peak_since_entry, close_px)
        else:
            track.held_bars = 0
            track.peak_since_entry = close_px

        edge = washout_reclaim(track, bars[sym], scale)
        trend_up = track.ema_f is not None and track.ema_f > track.ema_s and close_px > track.ema_f
        mom = track.momentum()
        want = 0.0
        if brake > 0 and (edge > 0 or (trend_up and mom > FRICTION)):
            want = target_weight(track, max(edge, mom)) * brake

        # exits first: trend break, trailing stop, or stale position
        trail = 3.0 * track.vol()
        stopped = held_qty and track.peak_since_entry > 0 and \
            close_px < track.peak_since_entry * (1.0 - trail)
        if held_qty and (stopped or (not trend_up and edge == 0 and track.held_bars >= 6)
                         or brake == 0.0):
            orders.append({"side": "sell", "symbol": sym, "qty": held_qty,
                           "max_slippage_bps": SLIP_BPS})
            continue

        drift = want - held_w
        if abs(drift) < REBAL_BAND:
            continue
        expected = max(edge, mom if trend_up else 0.0)
        if drift > 0:
            notional = int(drift * equity)
            impact = state.impact_bps(sym, notional) / 10_000.0
            if expected <= FRICTION + impact:
                continue
            room = state.weight_room(sym)
            notional = min(notional, state.cash, max(room, 0))
            if notional > equity // 200:
                orders.append({"side": "buy", "symbol": sym,
                               "notional_quote_units": notional,
                               "max_slippage_bps": SLIP_BPS})
        elif held_qty:
            frac = min(1.0, -drift / max(held_w, 1e-9))
            qty = int(held_qty * frac)
            if qty > 0:
                orders.append({"side": "sell", "symbol": sym, "qty": qty,
                               "max_slippage_bps": SLIP_BPS})
    return orders[:8]


if __name__ == "__main__":
    makefun_bars.run(on_batch)
