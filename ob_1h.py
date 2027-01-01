"""1 घंटे की पेपर ट्रेडिंग: Order Block, KN Smart TP SL, OD Software।
कोई असली ऑर्डर नहीं लगता।"""
import csv
import gzip
import json
import os
import time
from datetime import datetime, timedelta
from urllib.parse import quote

import requests

from orb_paper import IST, at, send

PERIODS = 5
MIN_SCORE = 7          # इससे कम स्कोर का अलर्ट नहीं
MIN_OPTION_SCORE = 7   # इतने या ज़्यादा स्कोर पर ही ऑप्शन
BUY_ONLY = True        # False करने पर SELL अलर्ट भी आएँगे
OPTIONS = {}           # स्टॉक के ऑप्शन contract
STATE_FILE = "ob_state.json"
TRADES_FILE = "ob_trades.csv"
NSE_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
BASE = "https://api.upstox.com/v3/historical-candle"


def fo_stocks():
    """NSE के F&O वाले सभी स्टॉक।"""
    r = requests.get(NSE_URL, timeout=60)
    r.raise_for_status()
    out = {}
    for x in json.loads(gzip.decompress(r.content)):
        key = x.get("underlying_key") or ""
        if x.get("instrument_type") in ("CE", "PE"):
            OPTIONS.setdefault(key, []).append(x)
        if x.get("instrument_type") == "FUT" and key.startswith("NSE_EQ"):
            out[x.get("underlying_symbol") or x.get("asset_symbol")] = key
    return out


def get(url, token):
    for wait in (2, 10, None):
        r = requests.get(url, headers={"Accept": "application/json",
                                       "Authorization": f"Bearer {token}"}, timeout=30)
        if r.status_code == 429 and wait:
            time.sleep(wait)
            continue
        r.raise_for_status()
        time.sleep(0.15)
        return r.json()["data"]["candles"]


def hourly(key, token, now):
    """पूरी बन चुकी 1 घंटे की कैंडल (पिछले 80 दिन + आज)।"""
    k = quote(key, safe="")
    today = now.date()
    rows = get(f"{BASE}/{k}/hours/1/{today}/{today - timedelta(days=80)}", token)
    rows += get(f"{BASE}/intraday/{k}/hours/1", token)
    out = {}
    for c in rows:
        t = datetime.fromisoformat(c[0]).astimezone(IST)
        end = min(t + timedelta(hours=1), at(t.date(), (15, 30)))
        if end <= now:
            out[t] = {"t": t, "o": c[1], "h": c[2], "l": c[3], "c": c[4], "v": c[5]}
    return [out[t] for t in sorted(out)]


def rsi(closes, n=14):
    diff = [b - a for a, b in zip(closes, closes[1:])]
    up = sum(max(d, 0) for d in diff[:n]) / n
    down = sum(max(-d, 0) for d in diff[:n]) / n
    for d in diff[n:]:
        up = (up * (n - 1) + max(d, 0)) / n
        down = (down * (n - 1) + max(-d, 0)) / n
    return 100.0 if down == 0 else 100 - 100 / (1 + up / down)


def ema(values, n=50):
    e = values[0]
    for v in values[1:]:
        e += (v - e) * 2 / (n + 1)
    return e


def ema_list(values, n):
    out = [values[0]]
    for v in values[1:]:
        out.append(out[-1] + (v - out[-1]) * 2 / (n + 1))
    return out


def crossed_up(a, b, i):
    return a[i] > b[i] and a[i - 1] <= b[i - 1]


def crossed_down(a, b, i):
    return a[i] < b[i] and a[i - 1] >= b[i - 1]


def kn_marks(data):
    """KN Smart TP SL: EMA 5/13 क्रॉस। {कैंडल नंबर: +1 या -1}"""
    close = [c["c"] for c in data]
    fast, slow = ema_list(close, 5), ema_list(close, 13)
    return {i: 1 if crossed_up(fast, slow, i) else -1
            for i in range(1, len(data))
            if crossed_up(fast, slow, i) or crossed_down(fast, slow, i)}


def atr_list(data, n=14):
    tr = [data[0]["h"] - data[0]["l"]]
    for prev, c in zip(data, data[1:]):
        tr.append(max(c["h"] - c["l"], abs(c["h"] - prev["c"]),
                      abs(c["l"] - prev["c"])))
    out = [sum(tr[:n]) / n] * min(n, len(tr))
    for v in tr[n:]:
        out.append((out[-1] * (n - 1) + v) / n)
    return out


def od_marks(data):
    """OD Software: Range Filter (3.5, 14, 27) + EMA 50, या EMA 8/55 क्रॉस।"""
    close = [c["c"] for c in data]
    rng = ema_list([a * 3.5 for a in atr_list(data)], 27)
    filt = []
    for i, x in enumerate(close):
        prev = filt[-1] if filt else 0
        if i < 50:
            filt.append(x)
        elif x > prev:
            filt.append(max(prev, x - rng[i]))
        else:
            filt.append(min(prev, x + rng[i]))
    e8, e50, e55 = ema_list(close, 8), ema_list(close, 50), ema_list(close, 55)
    marks = {}
    for i in range(1, len(data)):
        if (crossed_up(close, filt, i) and close[i] > e50[i]) or crossed_up(e8, e55, i):
            marks[i] = 1
        if (crossed_down(close, filt, i) and close[i] < e50[i]) or crossed_down(e8, e55, i):
            marks[i] = -1
    return marks


def ob_signal(data):
    ob, run = data[-PERIODS - 1], data[-PERIODS:]
    if ob["c"] < ob["o"] and all(c["c"] > c["o"] for c in run):
        return 1, ob["l"]
    if ob["c"] > ob["o"] and all(c["c"] < c["o"] for c in run):
        return -1, ob["h"]
    return None


def make_signal(data, strategy, sign, sl, targets):
    closes = [c["c"] for c in data]
    before = data[-PERIODS - 21:-PERIODS - 1]
    avg = sum(c["v"] for c in before) / len(before)
    run = data[-PERIODS:]
    ratio = sum(c["v"] for c in run) / PERIODS / avg if avg else 0
    r = rsi(closes)
    r_side = r if sign == 1 else 100 - r
    start = data[-PERIODS - 1]["c"]
    move = (closes[-1] - start) / start * 100 * sign

    # स्कोर 10 में से
    score = 3 if ratio >= 1.5 else 1 if ratio >= 1 else 0
    score += 3 if 55 <= r_side <= 70 else 1 if 50 <= r_side <= 80 else 0
    score += 2 if (closes[-1] - ema(closes)) * sign > 0 else 0
    score += 2 if move >= 2 else 1 if move >= 1 else 0
    return {"strategy": strategy, "side": "BUY" if sign == 1 else "SELL",
            "sign": sign, "entry": closes[-1], "sl": sl, "targets": targets,
            "rsi": r, "volume": data[-1]["v"], "ratio": ratio,
            "score": score, "time": data[-1]["t"].isoformat()}


def find_signals(data):
    """आखिरी पूरी कैंडल पर तीनों सॉफ्टवेयर के सिग्नल।"""
    if len(data) < 60:
        return []
    last, entry, out = len(data) - 1, data[-1]["c"], []

    ob = ob_signal(data)
    if ob:
        sign, sl = ob
        risk = (entry - sl) * sign
        if risk > 0:
            out.append(make_signal(data, "ORDER BLOCK", sign, sl,
                                   [entry + sign * risk * n for n in (1, 2, 3)]))
    sign = kn_marks(data).get(last)
    if sign:
        risk = atr_list(data)[-1] * 1.5
        out.append(make_signal(data, "KN SMART", sign, entry - sign * risk,
                               [entry + sign * risk * n for n in (1, 2, 3)]))
    sign = od_marks(data).get(last)
    if sign:
        out.append(make_signal(data, "OD SOFTWARE", sign, entry * (1 - sign * 0.01),
                               [entry * (1 + sign * 0.02)]))
    return out


def opposite_times(strategy, sign, data):
    """KN और OD में उलटा सिग्नल आने पर ट्रेड बंद होता है।"""
    marks = {"KN SMART": kn_marks, "OD SOFTWARE": od_marks}.get(strategy)
    if not marks:
        return set()
    return {data[i]["t"] for i, m in marks(data).items() if m == -sign}


def summary():
    if not os.path.exists(TRADES_FILE):
        return
    with open(TRADES_FILE) as f:
        rows = list(csv.DictReader(f))
    lines = ["📊 PAPER TRADING 1 घंटा: अब तक का नतीजा"]
    groups = {}
    for r in rows:
        kind = " (ऑप्शन)" if r["name"].endswith((" CE", " PE")) else ""
        groups.setdefault(r["strategy"] + kind, []).append(float(r["percent"]))
    for name, v in sorted(groups.items()):
        wins = sum(x > 0 for x in v)
        lines.append(f"{name}: {len(v)} ट्रेड, {wins} फ़ायदे में "
                     f"({wins / len(v) * 100:.0f}%), औसत {sum(v) / len(v):+.2f}%")
    send("\n".join(lines))


def message(name, s):
    strong = "STRONG " if s["score"] >= 7 else ""
    icon = "🟢" if s["side"] == "BUY" else "🔴"
    targets = " / ".join(f"{t:.2f}" for t in s["targets"])
    return (f"📋 PAPER TRADING (1 घंटा {s['strategy']})\n"
            f"{icon} {strong}{s['side']}: {name}\n"
            f"Entry: {s['entry']:.2f}\nSL: {s['sl']:.2f}\n"
            f"Target: {targets}\n"
            f"Volume: {s['volume']:,} (5 घंटे: औसत का {s['ratio']:.1f} गुना)\n"
            f"RSI: {s['rsi']:.0f}\n"
            f"Score: {s['score']}/10 (ताक़त {s['score'] * 10}%)")


def pick_option(rows, kind, price, today):
    """ATM strike, कम से कम 5 दिन बाद की सबसे नज़दीकी एक्सपायरी।"""
    def expiry(x):
        return datetime.fromtimestamp(x["expiry"] / 1000, IST).date()
    good = [x for x in rows if x["instrument_type"] == kind
            and (expiry(x) - today).days >= 5]
    if not good:
        return None
    first = min(expiry(x) for x in good)
    best = min((x for x in good if expiry(x) == first),
               key=lambda x: abs(x["strike_price"] - price))
    return {**best, "date": str(first)}


def option_trade(name, key, s, token, state):
    """BUY सिग्नल = CE खरीदें, SELL सिग्नल = PE खरीदें (पेपर)।"""
    kind = "CE" if s["side"] == "BUY" else "PE"
    now = datetime.now(IST)
    o = pick_option(OPTIONS.get(key, []), kind, s["entry"], now.date())
    if not o:
        return
    r = requests.get("https://api.upstox.com/v3/market-quote/ltp",
                     params={"instrument_key": o["instrument_key"]},
                     headers={"Accept": "application/json",
                              "Authorization": f"Bearer {token}"}, timeout=30)
    r.raise_for_status()
    q = next(iter(r.json()["data"].values()), None)
    if not q or not q.get("volume") or not q.get("last_price"):
        return  # आज ट्रेड नहीं हुआ, भाव भरोसेमंद नहीं
    price = q["last_price"]
    label = f"{s['strategy']}: {name} {o['strike_price']:g} {kind}"
    if label in state["open"]:
        return
    sl = price * 0.75
    targets = [price * 1.25, price * 1.5, price * 1.75]
    send(f"📋 PAPER TRADING (स्टॉक ऑप्शन, {s['strategy']})\n"
         f"🟢 BUY {label.split(': ', 1)[1]}\nExpiry: {o['date']}\nLot: {o.get('lot_size')}\n"
         f"Buy भाव: {price:.2f}\nSL: {sl:.2f}\n"
         f"Target: {targets[0]:.2f} / {targets[1]:.2f} / {targets[2]:.2f}\n"
         f"Option volume: {q['volume']:,}\nStock score: {s['score']}/10")
    state["open"][label] = {"strategy": s["strategy"], "side": "BUY", "sign": 1, "entry": price, "sl": sl,
                            "targets": targets, "score": s["score"], "hit": 0,
                            "key": o["instrument_key"], "expiry": o["date"],
                            "time": now.isoformat()}


def update(name, p, data, exits=()):
    """खुले पेपर ट्रेड में SL/Target जाँचो। True = ट्रेड बंद।"""
    buy = p["sign"] == 1
    for c in data:
        if c["t"] <= datetime.fromisoformat(p["time"]):
            continue
        exit_price = reason = None
        if (c["l"] <= p["sl"]) if buy else (c["h"] >= p["sl"]):
            gap = c["o"] < p["sl"] if buy else c["o"] > p["sl"]
            exit_price, reason = (c["o"] if gap else p["sl"]), "SL"
        else:
            while p["hit"] < len(p["targets"]):
                target = p["targets"][p["hit"]]
                if not ((c["h"] >= target) if buy else (c["l"] <= target)):
                    break
                p["hit"] += 1
                send(f"📋 PAPER: {name} Target {p['hit']} ✅ {target:.2f}")
            if p["hit"] == len(p["targets"]):
                exit_price, reason = p["targets"][-1], "आखिरी TARGET"
            elif c["t"] in exits:
                exit_price, reason = c["c"], "उलटा सिग्नल"
        p["time"] = c["t"].isoformat()
        if reason:
            points = (exit_price - p["entry"]) * p["sign"]
            send(f"📋 PAPER बंद: {name} ({reason})\nExit: {exit_price:.2f}\n"
                 f"Points: {points:+.2f}")
            new = not os.path.exists(TRADES_FILE)
            with open(TRADES_FILE, "a", newline="") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(["date", "strategy", "name", "side", "entry", "exit",
                                "reason", "targets_hit", "points", "percent", "score"])
                w.writerow([c["t"].date(), p["strategy"], name.split(": ", 1)[1], p["side"], p["entry"],
                            round(exit_price, 2), reason, p["hit"],
                            round(points, 2), round(points / p["entry"] * 100, 2), p["score"]])
            return True
    return False


def main():
    now = datetime.now(IST)
    if now.weekday() >= 5:
        return
    token = os.environ["UPSTOX_TOKEN"]
    state = {"open": {}, "seen": {}}
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as f:
            state = json.load(f)
    stocks = fo_stocks()
    if not stocks:
        raise SystemExit("स्टॉक लिस्ट खाली है")
    names = dict(stocks)
    for label, p in state["open"].items():
        names.setdefault(label.split(": ", 1)[1], p["key"])
    found, errors = [], []
    for name, key in names.items():
        try:
            data = hourly(key, token, now)
            for label, p in list(state["open"].items()):
                if label.split(": ", 1)[1] != name:
                    continue
                exits = () if "expiry" in p else opposite_times(p["strategy"], p["sign"], data)
                if update(label, p, data, exits):
                    del state["open"][label]
                elif p.get("expiry", "9999") <= str(now.date()) and (now.hour, now.minute) >= (15, 30):
                    last = data[-1]["c"] if data else p["entry"]
                    send(f"📋 PAPER बंद: {label} (EXPIRY)\nआखिरी भाव: {last:.2f}\n"
                         f"Points: {last - p['entry']:+.2f}")
                    del state["open"][label]
            if name not in stocks:
                continue  # ऑप्शन पर नया सिग्नल नहीं ढूँढना
            if not data or data[-1]["t"].date() != now.date():
                continue
            for s in find_signals(data):
                label = f"{s['strategy']}: {name}"
                if (s["score"] >= MIN_SCORE and (s["sign"] == 1 or not BUY_ONLY)
                        and label not in state["open"]
                        and state["seen"].get(label) != s["time"]):
                    found.append((name, key, label, s))
        except Exception as e:
            errors.append(f"{name}: {e}")
    found.sort(key=lambda x: -x[3]["score"])
    for name, key, label, s in found:
        try:
            send(message(name, s))
            state["seen"][label] = s["time"]
            state["open"][label] = {**s, "key": key, "hit": 0}
            time.sleep(3)
            if s["score"] >= MIN_OPTION_SCORE:
                option_trade(name, key, s, token, state)
                time.sleep(3)
        except Exception as e:
            errors.append(f"{name}: {e}")
    if (now.hour, now.minute) >= (15, 30):
        try:
            summary()
        except Exception as e:
            errors.append(f"summary: {e}")
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)
    print(f"जाँचे: {len(names)}, नए सिग्नल: {len(found)}, गलती: {len(errors)}")
    if errors:
        print("\n".join(errors[:20]))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
