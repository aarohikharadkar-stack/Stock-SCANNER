"""1 घंटे के सिग्नल, पेपर ट्रेडिंग। कोई असली ऑर्डर नहीं लगता।
तीन Pine script के नियम: Order Block Finder, KN Smart TP SL, OD Software Unified।"""
import csv
import gzip
import json
import os
import re
import time
from datetime import datetime, timedelta
from urllib.parse import quote

import requests

from orb_paper import IST, at

PERIODS = 5
MIN_OPTION_SCORE = 7 # इतने या ज़्यादा स्कोर पर ही ऑप्शन
MIN_SIGNAL_SCORE = 7 # इससे कम स्कोर वाला सिग्नल नहीं भेजना
MIN_PRICE = 500 # इससे महंगे स्टॉक पर ही नया सिग्नल
OPTIONS = {} # स्टॉक के ऑप्शन contract
STATE_FILE = "ob_state.json"
TRADES_FILE = "ob_trades.csv"
NSE_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
BASE = "https://api.upstox.com/v3/historical-candle"
MCX_URL = "https://assets.upstox.com/market-quote/instruments/exchange/MCX.json.gz"
INDICES = {"NIFTY": "NSE_INDEX|Nifty 50", "BANKNIFTY": "NSE_INDEX|Nifty Bank"}
COMMODITIES = ("CRUDEOIL", "NATURALGAS", "GOLD")
INDEX_FUT = {} # इंडेक्स का वॉल्यूम उसके फ़्यूचर से


def tv(symbol):
    return "https://www.tradingview.com/chart/?symbol=" + quote(symbol, safe="")


def buttons(name):
    """ऑप्शन हो तो Option Premium चार्ट और शेयर चार्ट, दोनों बटन।"""
    parts = name.split("|")[0].split()
    base = parts[0]
    exchange = "MCX" if base in COMMODITIES else "NSE"
    clean = base.replace("&", "_").replace("-", "_")
    row = []
    if len(parts) == 4: # NAME STRIKE CE/PE EXPIRY
        _, strike, kind, expiry = parts
        symbol = f"{exchange}:{clean}{expiry.replace('-', '')[2:]}{kind[0]}{strike}"
        row.append({"text": "🎯 Option Premium चार्ट", "url": tv(symbol)})
    share = f"MCX:{base}1!" if exchange == "MCX" else f"NSE:{clean}"
    row.append({"text": "📈 शेयर चार्ट", "url": tv(share)})
    return [row]


def strength(score):
    return "💪 STRONG" if score >= 7 else "👌 MEDIUM" if score >= 4 else "⚠️ WEAK"


def rsi_text(value, sign):
    side = "Buying" if sign == 1 else "Selling"
    x = value if sign == 1 else 100 - value
    if x > 80:
        word = f"{side} बहुत ज़्यादा हो चुकी, सावधान"
    elif 55 <= x <= 70:
        word = f"STRONG {side}"
    elif x >= 50:
        word = f"MEDIUM {side}"
    else:
        word = f"WEAK {side}"
    return f"RSI: {value:.0f} ({word})"


def levels(p):
    """Entry, SL और तीनों टारगेट; लग चुके टारगेट पर ✅।"""
    lines = [f"Entry: {p['entry']:.2f}", f"SL: {p['sl']:.2f}"]
    for i, t in enumerate(p["targets"]):
        lines.append(f"Target {i + 1}: {t:.2f}" + (" ✅" if i < p.get("hit", 0) else ""))
    return "\n".join(lines)


def send(text, name=None, reply=None):
    """Telegram पर मैसेज भेजो, मैसेज की id लौटाओ।"""
    raw = os.environ.get("TELEGRAM_TOKEN", "")
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip().strip("\"'")
    # secret में "bot", स्पेस या कोट आ गए हों तो सिर्फ़ असली टोकन निकालो
    m = re.search(r"\d+:[A-Za-z0-9_-]{30,}", raw)
    if not m:
        raise RuntimeError("TELEGRAM_TOKEN खाली या गलत है")
    if not chat:
        raise RuntimeError("TELEGRAM_CHAT_ID खाली है")
    data = {"chat_id": chat, "text": text}
    if name:
        data["reply_markup"] = json.dumps({"inline_keyboard": buttons(name)})
    if reply:
        data["reply_parameters"] = json.dumps(
            {"message_id": reply, "allow_sending_without_reply": True})
    for wait in (5, 20, None):
        try:
            r = requests.post(f"https://api.telegram.org/bot{m.group()}/sendMessage",
                              data=data, timeout=30)
        except requests.RequestException:
            raise RuntimeError("Telegram से कनेक्शन नहीं हुआ") from None
        if r.status_code == 429 and wait:
            time.sleep(wait)
            continue
        if r.status_code in (401, 404):
            raise RuntimeError("Telegram टोकन गलत या पुराना है, BotFather से नया लेकर "
                               "TELEGRAM_TOKEN secret में डालें")
        if not r.ok:
            raise RuntimeError(f"Telegram error {r.status_code}: {r.text[:200]}")
        return r.json()["result"]["message_id"]


def fo_stocks():
    """NSE के F&O वाले सभी स्टॉक।"""
    r = requests.get(NSE_URL, timeout=60)
    r.raise_for_status()
    out = {}
    futures = {}
    for x in json.loads(gzip.decompress(r.content)):
        key = x.get("underlying_key") or ""
        if x.get("instrument_type") in ("CE", "PE"):
            OPTIONS.setdefault(key, []).append(x)
        if x.get("instrument_type") == "FUT" and key.startswith("NSE_EQ"):
            out[x.get("underlying_symbol") or x.get("asset_symbol")] = key
        if x.get("instrument_type") == "FUT" and key in INDICES.values():
            futures.setdefault(key, []).append(x)
    for key, rows in futures.items():
        live = [x for x in rows if x["expiry"] / 1000 > time.time()]
        if live:
            INDEX_FUT[key] = min(live, key=lambda x: x["expiry"])["instrument_key"]
    return out


def commodities(today):
    """MCX: सबसे नज़दीकी ऑप्शन एक्सपायरी और उसका फ़्यूचर।"""
    r = requests.get(MCX_URL, timeout=60)
    r.raise_for_status()
    rows = json.loads(gzip.decompress(r.content))
    out, missing = {}, []
    for name in COMMODITIES:
        mine = [x for x in rows if str(x.get("trading_symbol", "")).startswith(name + " ")]
        opts = [x for x in mine if x.get("instrument_type") in ("CE", "PE")
                and (datetime.fromtimestamp(x["expiry"] / 1000, IST).date() - today).days >= 5]
        if opts:
            first = min(x["expiry"] for x in opts)
            futs = [x for x in mine if x.get("instrument_type") == "FUT" and x["expiry"] >= first]
            if futs:
                key = min(futs, key=lambda x: x["expiry"])["instrument_key"]
                out[name] = key
                OPTIONS[key] = [x for x in opts if x["expiry"] == first]
                continue
        missing.append(f"{name}: MCX का contract नहीं मिला")
    return out, missing


def closing(key):
    """बाज़ार बंद होने का समय (MCX रात तक चलता है)।"""
    return (23, 55) if key.startswith("MCX") else (15, 30)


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
    """पूरी बन चुकी 1 घंटे की कैंडल (पिछले 40 दिन + आज)।"""
    k = quote(key, safe="")
    today = now.date()
    rows = get(f"{BASE}/{k}/hours/1/{today}/{today - timedelta(days=89)}", token)
    rows += get(f"{BASE}/intraday/{k}/hours/1", token)
    out = {}
    for c in rows:
        t = datetime.fromisoformat(c[0]).astimezone(IST)
        end = min(t + timedelta(hours=1), at(t.date(), closing(key)))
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


def ema_series(values, n):
    """Pine के ta.ema जैसा।"""
    out = [values[0]]
    for v in values[1:]:
        out.append(out[-1] + (v - out[-1]) * 2 / (n + 1))
    return out


def atr_series(data, n=14):
    """Pine के ta.atr जैसा (RMA)।"""
    tr = [data[0]["h"] - data[0]["l"]]
    tr += [max(c["h"] - c["l"], abs(c["h"] - p["c"]), abs(c["l"] - p["c"]))
           for p, c in zip(data, data[1:])]
    out = [sum(tr[:i + 1]) / (i + 1) for i in range(min(n, len(tr)))]
    for v in tr[n:]:
        out.append((out[-1] * (n - 1) + v) / n)
    return out


def crossed(a, b, sign):
    """आख़िरी कैंडल पर a ने b को ऊपर (sign=1) या नीचे (sign=-1) काटा।"""
    return (a[-1] - b[-1]) * sign > 0 and (a[-2] - b[-2]) * sign <= 0


def build(source, data, sign, sl, targets=None):
    """सिग्नल के साथ स्कोर, RSI, वॉल्यूम।"""
    entry = data[-1]["c"]
    risk = (entry - sl) * sign
    if risk <= 0:
        return None
    closes = [c["c"] for c in data]
    bars = PERIODS if source == "Order Block" else 1
    before = data[-bars - 20:-bars]
    avg = sum(c["v"] for c in before) / len(before)
    volume = sum(c["v"] for c in data[-bars:])
    ratio = volume / bars / avg if avg else 0
    r = rsi(closes)
    r_side = r if sign == 1 else 100 - r
    move = abs(closes[-1] - closes[-PERIODS - 1]) / closes[-PERIODS - 1] * 100

    # स्कोर 10 में से
    score = 3 if ratio >= 1.5 else 1 if ratio >= 1 else 0
    score += 3 if 55 <= r_side <= 70 else 1 if 50 <= r_side <= 80 else 0
    score += 2 if (entry - ema_series(closes, 50)[-1]) * sign > 0 else 0
    score += 2 if move >= 2 else 1 if move >= 1 else 0
    return {"source": source, "side": "BUY" if sign == 1 else "SELL", "sign": sign,
            "entry": entry, "sl": sl,
            "targets": targets or [entry + sign * risk * n for n in (1, 2, 3)],
            "rsi": r, "volume": volume, "ratio": ratio,
            "score": score, "time": data[-1]["t"].isoformat()}


def order_block(data):
    ob, run = data[-PERIODS - 1], data[-PERIODS:]
    if ob["c"] < ob["o"] and all(c["c"] > c["o"] for c in run):
        return build("Order Block", data, 1, ob["l"])
    if ob["c"] > ob["o"] and all(c["c"] < c["o"] for c in run):
        return build("Order Block", data, -1, ob["h"])


def kn_smart(data):
    """EMA 5 और 13 का क्रॉस, SL = 1.5 ATR, टारगेट 1R/2R/3R।"""
    closes = [c["c"] for c in data]
    fast, slow = ema_series(closes, 5), ema_series(closes, 13)
    for sign in (1, -1):
        if crossed(fast, slow, sign):
            return build("KN Smart", data, sign, closes[-1] - sign * atr_series(data)[-1] * 1.5)


def od_software(data):
    """Range Filter क्रॉस (EMA 50 के साथ) या EMA 8 और 55 का क्रॉस।"""
    closes = [c["c"] for c in data]
    ranges = ema_series([a * 3.5 for a in atr_series(data)], 27)
    filt = []
    for i, (x, r) in enumerate(zip(closes, ranges)):
        if i < 50:
            filt.append(x)
        elif x > filt[-1]:
            filt.append(max(filt[-1], x - r))
        else:
            filt.append(min(filt[-1], x + r))
    e8, e50, e55 = (ema_series(closes, n) for n in (8, 50, 55))
    long = (crossed(closes, filt, 1) and closes[-1] > e50[-1]) or crossed(e8, e55, 1)
    short = (crossed(closes, filt, -1) and closes[-1] < e50[-1]) or crossed(e8, e55, -1)
    if not long and not short:
        return None
    sign = 1 if long else -1
    entry = closes[-1]
    # script का SL 1% और टारगेट 2% (यहाँ T2), साथ में 1% और 3%
    return build("OD Software", data, sign, entry * (1 - sign * 0.01),
                 [entry * (1 + sign * n / 100) for n in (1, 2, 3)])


def find_signals(data):
    """आख़िरी पूरी कैंडल पर तीनों script के सिग्नल।"""
    if len(data) < 60:
        return []
    return [s for s in (f(data) for f in (order_block, kn_smart, od_software)) if s]


def banner(s):
    return f"🔔 {s['source']} पर 1 घंटे में {s['side']} सिग्नल आया है"


def order_blocks(data):
    """सबसे ताज़ा Bullish और Bearish Order Block का दायरा।"""
    bull = bear = None
    for i in range(len(data) - PERIODS - 1, -1, -1):
        ob, run = data[i], data[i + 1:i + 1 + PERIODS]
        if not bull and ob["c"] < ob["o"] and all(c["c"] > c["o"] for c in run):
            bull = (ob["l"], ob["o"])
        if not bear and ob["c"] > ob["o"] and all(c["c"] < c["o"] for c in run):
            bear = (ob["o"], ob["h"])
        if bull and bear:
            break
    return bull, bear


def footer(s):
    """स्कोर, RSI, candle का समय और Order Block।"""
    lines = [f"⭐ Score: {s['score']}/10 {strength(s['score'])}",
             rsi_text(s["rsi"], s["sign"]),
             "Candle: " + datetime.fromisoformat(s["time"]).strftime("%d-%b %H:%M")]
    for icon, word, zone in zip(("🟩", "🟥"), ("Bullish", "Bearish"), s["blocks"]):
        if zone:
            lines.append(f"{icon} {word} OB: {zone[0]:,.2f} – {zone[1]:,.2f}")
    return "\n".join(lines)


def message(name, s):
    """ऑप्शन न मिले तब सिर्फ़ शेयर वाला मैसेज।"""
    icon = "🟢🟢" if s["side"] == "BUY" else "🔴🔴"
    return (f"{banner(s)}\n📋 PAPER TRADING\n{icon} {s['side']} — {name} | TF: 1h\n"
            f"{levels(s)}\n"
            f"📊 Stock Volume: औसत का {s['ratio']:.1f}x\n"
            f"{footer(s)}")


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


def open_interest(key, token, today):
    """(OI, पिछले दिन से बदलाव)। न मिले तो None।"""
    try:
        r = requests.get("https://api.upstox.com/v2/market-quote/quotes",
                         params={"instrument_key": key},
                         headers={"Accept": "application/json",
                                  "Authorization": f"Bearer {token}"}, timeout=30)
        r.raise_for_status()
        oi = next(iter(r.json()["data"].values()))["oi"]
    except Exception:
        return None, None
    try:
        rows = get(f"{BASE}/{quote(key, safe='')}/days/1/{today - timedelta(days=1)}/"
                   f"{today - timedelta(days=10)}", token)
        return oi, oi - max(rows, key=lambda c: c[0])[6]
    except Exception:
        return oi, None


def option_trade(name, key, s, token, state):
    """BUY = CALL, SELL = PUT (पेपर)। मैसेज भेज दिया तो True।"""
    kind = "CE" if s["side"] == "BUY" else "PE"
    now = datetime.now(IST)
    o = pick_option(OPTIONS.get(key, []), kind, s["entry"], now.date())
    if not o:
        return False
    r = requests.get("https://api.upstox.com/v3/market-quote/ltp",
                     params={"instrument_key": o["instrument_key"]},
                     headers={"Accept": "application/json",
                              "Authorization": f"Bearer {token}"}, timeout=30)
    r.raise_for_status()
    q = next(iter(r.json()["data"].values()), None)
    if not q or not q.get("volume") or not q.get("last_price"):
        return False # आज ट्रेड नहीं हुआ, भाव भरोसेमंद नहीं
    price = q["last_price"]
    label = f"{name} {o['strike_price']:g} {kind} {o['date']}"
    trade = {"side": "BUY", "sign": 1, "entry": price, "sl": price * 0.75,
             "targets": [price * 1.25, price * 1.5, price * 1.75],
             "score": s["score"], "hit": 0, "key": o["instrument_key"],
             "expiry": o["date"], "time": now.isoformat()}
    t1, t2, t3 = trade["targets"]
    s1, s2, s3 = s["targets"]
    oi, change = open_interest(o["instrument_key"], token, now.date())
    volume = f"📊 Option Volume: {q['volume']:,}"
    if oi is not None:
        volume += f" | OI: {oi:,.0f}"
        if change is not None:
            volume += f" (बदलाव {change:+,.0f})"
    title = "🟢🟢 CALL BUY" if kind == "CE" else "🔴🔴 PUT BUY"
    trade["msg"] = send(
        f"{banner(s)}\n📋 PAPER TRADING\n{title} — {name}\n"
        f"Strike: {o['strike_price']:g} {kind} | Expiry: {o['date']} | TF: 1h\n"
        f"Lot: {o.get('lot_size')}\n"
        f"Premium: ₹{price:.2f}\n"
        f"🎯 T1: {t1:.2f} | T2: {t2:.2f} | T3: {t3:.2f}\n"
        f"🛑 Stop Loss: {trade['sl']:.2f}\n\n"
        f"Spot: {s['entry']:,.2f}\n"
        f"Spot T1/T2/T3: {s1:,.2f} / {s2:,.2f} / {s3:,.2f}\n"
        f"Spot SL: {s['sl']:,.2f}\n"
        f"{volume}\n"
        f"📊 Stock Volume: औसत का {s['ratio']:.1f}x\n"
        f"{footer(s)}", label)
    state["open"][f"{label}|{s['source']}"] = trade
    return True


def title_of(name):
    """label से expiry हटाकर दिखाने वाला नाम।"""
    label, _, source = name.partition("|")
    return " ".join(label.split()[:3]) + (f" ({source})" if source else "")


def update(name, p, data):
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
            while p["hit"] < 3:
                target = p["targets"][p["hit"]]
                if not ((c["h"] >= target) if buy else (c["l"] <= target)):
                    break
                p["hit"] += 1
                send(f"🎯✅ T{p['hit']} HIT — {title_of(name)}\n"
                     f"भाव अभी: ₹{c['c']:.2f} (T{p['hit']}: {target:.2f})\n"
                     f"Entry: ₹{p['entry']:.2f}", name, p.get("msg"))
            if p["hit"] == 3:
                exit_price, reason = p["targets"][2], "TARGET 3"
        p["time"] = c["t"].isoformat()
        if reason:
            points = (exit_price - p["entry"]) * p["sign"]
            title = "🛑 STOP LOSS HIT" if reason == "SL" else "🏆 तीनों TARGET पूरे"
            send(f"{title} — {title_of(name)}\nExit: ₹{exit_price:.2f}\n"
                 f"Entry: ₹{p['entry']:.2f}\nPoints: {points:+.2f}", name, p.get("msg"))
            new = not os.path.exists(TRADES_FILE)
            with open(TRADES_FILE, "a", newline="") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(["date", "name", "side", "entry", "exit",
                                "reason", "targets_hit", "points", "score"])
                w.writerow([c["t"].date(), name, p["side"], p["entry"],
                            round(exit_price, 2), reason, p["hit"],
                            round(points, 2), p["score"]])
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
    # पहले के कमज़ोर पेपर ट्रेड हटाओ, ताकि उनके Target/SL मैसेज न आएँ
    state["open"] = {n: p for n, p in state["open"].items()
                     if p["score"] >= MIN_SIGNAL_SCORE}
    stocks = fo_stocks()
    if not stocks:
        raise SystemExit("स्टॉक लिस्ट खाली है")
    stocks.update(INDICES)
    errors = []
    try:
        mcx, missing = commodities(now.date())
        stocks.update(mcx)
        errors += missing
    except Exception as e:
        errors.append(f"MCX: {e}")
    names = {**stocks, **{n: p["key"] for n, p in state["open"].items()}}
    found = []
    datasets = {}
    done_names = set()
    for name, key in names.items():
        try:
            data = hourly(key, token, now)
            if key in INDEX_FUT:
                volume = {c["t"]: c["v"] for c in hourly(INDEX_FUT[key], token, now)}
                for c in data:
                    c["v"] = volume.get(c["t"], 0)
            p = state["open"].get(name)
            if p and update(name, p, data):
                del state["open"][name]
                p = None
            elif p and p.get("expiry", "9999") <= str(now.date()) and (now.hour, now.minute) >= closing(p["key"]):
                last = data[-1]["c"] if data else p["entry"]
                send(f"📋 PAPER बंद: {name} (EXPIRY)\nआखिरी भाव: {last:.2f}\n"
                     f"Points: {(last - p['entry']) * p['sign']:+.2f}", name, p.get("msg"))
                del state["open"][name]
            name = name.split("|")[0]
            if name not in stocks:
                continue # ऑप्शन पर नया सिग्नल नहीं ढूँढना
            special = name in INDICES or name in COMMODITIES
            if not data or (not special and data[-1]["c"] <= MIN_PRICE):
                continue
            if name in done_names:
                continue
            done_names.add(name)
            datasets[name] = data
            end = min(data[-1]["t"] + timedelta(hours=1), at(data[-1]["t"].date(), closing(key)))
            for s in find_signals(data):
                # सिर्फ़ STRONG स्कोर, और RSI भी उसी दिशा में (BUY >= 50, SELL <= 50)
                if s["score"] < MIN_SIGNAL_SCORE or (s["rsi"] - 50) * s["sign"] < 0:
                    continue
                tag = f"{name}|{s['source']}"
                # सिर्फ़ ताज़ा सिग्नल; एक स्टॉक में हर script का एक ही खुला ट्रेड
                busy = any(k.split("|")[0].split()[0] == name and k.endswith("|" + s["source"])
                           for k in state["open"])
                if not busy and state["seen"].get(tag) != s["time"] and now - end <= timedelta(hours=2):
                    found.append((name, stocks[name], s))
        except Exception as e:
            errors.append(f"{name}: {e}")
    found.sort(key=lambda x: -x[2]["score"])
    for name, key, s in found:
        try:
            s["blocks"] = order_blocks(datasets[name])
            done = False
            if s["score"] >= MIN_OPTION_SCORE:
                try:
                    done = option_trade(name, key, s, token, state)
                except Exception as e:
                    errors.append(f"{name}: {e}")
            if not done:
                msg = send(message(name, s), name)
                state["open"][f"{name}|{s['source']}"] = {**s, "key": key, "hit": 0, "msg": msg}
            state["seen"][f"{name}|{s['source']}"] = s["time"]
            time.sleep(3)
        except Exception as e:
            errors.append(f"{name}: {e}")
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)
    print(f"जाँचे: {len(names)}, नए सिग्नल: {len(found)}, गलती: {len(errors)}")
    if errors:
        print("\n".join(errors[:20]))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
