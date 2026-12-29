"""1 घंटे का Order Block, पेपर ट्रेडिंग। कोई असली ऑर्डर नहीं लगता।
OB नियम वही हैं जो Order Block Finder में हैं: 1 उलटी कैंडल + लगातार 5 कैंडल।"""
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


def chart(name):
    """TradingView चार्ट का लिंक। ऑप्शन में नीचे वाले स्टॉक/इंडेक्स का चार्ट।"""
    base = name.split()[0]
    if base in COMMODITIES:
        symbol = f"MCX:{base}1!"
    else:
        symbol = "NSE:" + base.replace("&", "_").replace("-", "_")
    return "https://www.tradingview.com/chart/?symbol=" + quote(symbol, safe="")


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
        data["reply_markup"] = json.dumps(
            {"inline_keyboard": [[{"text": "📈 Chart देखें", "url": chart(name)}]]})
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
    rows = get(f"{BASE}/{k}/hours/1/{today}/{today - timedelta(days=40)}", token)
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


def find_signal(data):
    if len(data) < 60:
        return None
    ob, run = data[-PERIODS - 1], data[-PERIODS:]
    if ob["c"] < ob["o"] and all(c["c"] > c["o"] for c in run):
        side, sign, sl = "BUY", 1, ob["l"]
    elif ob["c"] > ob["o"] and all(c["c"] < c["o"] for c in run):
        side, sign, sl = "SELL", -1, ob["h"]
    else:
        return None
    entry = data[-1]["c"]
    risk = (entry - sl) * sign
    if risk <= 0:
        return None
    closes = [c["c"] for c in data]
    before = data[-PERIODS - 21:-PERIODS - 1]
    avg = sum(c["v"] for c in before) / len(before)
    ratio = sum(c["v"] for c in run) / PERIODS / avg if avg else 0
    r = rsi(closes)
    r_side = r if sign == 1 else 100 - r
    move = abs(run[-1]["c"] - ob["c"]) / ob["c"] * 100

    # स्कोर 10 में से
    score = 3 if ratio >= 1.5 else 1 if ratio >= 1 else 0
    score += 3 if 55 <= r_side <= 70 else 1 if 50 <= r_side <= 80 else 0
    score += 2 if (entry - ema(closes)) * sign > 0 else 0
    score += 2 if move >= 2 else 1 if move >= 1 else 0
    return {"side": side, "sign": sign, "entry": entry, "sl": sl,
            "targets": [entry + sign * risk * n for n in (1, 2, 3)],
            "rsi": r, "volume": sum(c["v"] for c in run), "ratio": ratio,
            "score": score, "time": data[-1]["t"].isoformat()}


def message(name, s):
    icon = "🟢" if s["side"] == "BUY" else "🔴"
    return (f"📋 PAPER TRADING (1 घंटा Order Block)\n"
            f"{icon} {s['side']}: {name}\n"
            f"{levels(s)}\n"
            f"Score: {s['score']}/10 {strength(s['score'])}\n"
            f"{rsi_text(s['rsi'], s['sign'])}\n"
            f"Volume: {s['volume']:,} (औसत का {s['ratio']:.1f} गुना)")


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
        return # आज ट्रेड नहीं हुआ, भाव भरोसेमंद नहीं
    price = q["last_price"]
    label = f"{name} {o['strike_price']:g} {kind}"
    if label in state["open"]:
        return
    sl = price * 0.75
    targets = [price * 1.25, price * 1.5, price * 1.75]
    trade = {"side": "BUY", "sign": 1, "entry": price, "sl": sl,
             "targets": targets, "score": s["score"], "hit": 0,
             "key": o["instrument_key"], "expiry": o["date"],
             "time": now.isoformat()}
    trade["msg"] = send(f"📋 PAPER TRADING (ऑप्शन)\n"
                        f"🟢 BUY {label}\nExpiry: {o['date']}\nLot: {o.get('lot_size')}\n"
                        f"{levels(trade)}\n"
                        f"Signal score: {s['score']}/10 {strength(s['score'])}\n"
                        f"{name} {rsi_text(s['rsi'], s['sign'])}\n"
                        f"Option volume: {q['volume']:,}", label)
    state["open"][label] = trade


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
                send(f"📋 PAPER: {name}\n🎯 Target {p['hit']} लग गया ✅\n{levels(p)}",
                     name, p.get("msg"))
            if p["hit"] == 3:
                exit_price, reason = p["targets"][2], "TARGET 3"
        p["time"] = c["t"].isoformat()
        if reason:
            points = (exit_price - p["entry"]) * p["sign"]
            title = "🛑 Stop Loss लग गया" if reason == "SL" else "🏆 तीनों टारगेट पूरे"
            send(f"📋 PAPER बंद: {name}\n{title}\n{levels(p)}\n"
                 f"Exit: {exit_price:.2f}\nPoints: {points:+.2f}", name, p.get("msg"))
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
            if name not in stocks:
                continue # ऑप्शन पर नया सिग्नल नहीं ढूँढना
            special = name in INDICES or name in COMMODITIES
            if not data or (not special and data[-1]["c"] <= MIN_PRICE):
                continue
            s = find_signal(data)
            end = min(data[-1]["t"] + timedelta(hours=1), at(data[-1]["t"].date(), closing(key)))
            # सिर्फ़ ताज़ा सिग्नल, और एक स्टॉक में एक ही खुला ट्रेड
            if (s and not p and state["seen"].get(name) != s["time"]
                    and now - end <= timedelta(hours=2)):
                found.append((name, stocks[name], s))
        except Exception as e:
            errors.append(f"{name}: {e}")
    found.sort(key=lambda x: -x[2]["score"])
    for name, key, s in found:
        try:
            msg = send(message(name, s), name)
            state["seen"][name] = s["time"]
            state["open"][name] = {**s, "key": key, "hit": 0, "msg": msg}
            time.sleep(3)
            if s["score"] >= MIN_OPTION_SCORE:
                option_trade(name, key, s, token, state)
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
