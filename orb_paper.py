
"""ORB पेपर ट्रेडिंग: सिर्फ़ नकली ट्रेड। कोई असली ऑर्डर नहीं लगता।"""
import csv
import gzip
import json
import os
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import requests

IST = timezone(timedelta(hours=5, minutes=30))

# ===== सेटिंग =====
RANGE_MINUTES = 15 # ओपनिंग रेंज
CANDLE = 5 # कैंडल (मिनट)
TARGET_RR = 2 # टारगेट = रिस्क का 2 गुना

STATE_FILE = "orb_state.json"
TRADES_FILE = "orb_trades.csv"
MCX_URL = "https://assets.upstox.com/market-quote/instruments/exchange/MCX.json.gz"

NSE = {"open": (9, 15), "exit": (15, 15)}
MCX = {"open": (9, 0), "exit": (23, 15)}


def at(day, hm):
    return datetime(day.year, day.month, day.day, hm[0], hm[1], tzinfo=IST)


def mcx_future(rows, symbol, today):
    """सबसे नज़दीकी एक्सपायरी वाला फ्यूचर (आज एक्सपायर होने वाला छोड़कर)।"""
    best = None
    for r in rows:
        if r.get("instrument_type") != "FUT":
            continue
        if (r.get("underlying_symbol") or r.get("asset_symbol")) != symbol:
            continue
        expiry = datetime.fromtimestamp(r["expiry"] / 1000, IST).date()
        if expiry > today and (best is None or expiry < best[0]):
            best = (expiry, r["instrument_key"])
    return best[1] if best else None


def candles(key, token):
    url = ("https://api.upstox.com/v3/historical-candle/intraday/"
           f"{quote(key, safe='')}/minutes/{CANDLE}")
    r = requests.get(url, headers={"Accept": "application/json",
                                   "Authorization": f"Bearer {token}"}, timeout=30)
    r.raise_for_status()
    out = []
    for c in r.json()["data"]["candles"]:
        out.append({"t": datetime.fromisoformat(c[0]).astimezone(IST),
                    "o": c[1], "h": c[2], "l": c[3], "c": c[4]})
    return sorted(out, key=lambda x: x["t"])


def orb_trade(data, session, now):
    """आज की कैंडल से ट्रेड निकालो। दिन में एक ही ट्रेड।"""
    step = timedelta(minutes=CANDLE)
    day = now.date()
    start = at(day, session["open"])
    range_end = start + timedelta(minutes=RANGE_MINUTES)
    exit_time = at(day, session["exit"])
    # सिर्फ़ पूरी बन चुकी कैंडल
    done = [c for c in data if c["t"].date() == day and c["t"] + step <= now]
    opening = [c for c in done if start <= c["t"] < range_end]
    if len(opening) < RANGE_MINUTES // CANDLE:
        return None
    high = max(c["h"] for c in opening)
    low = min(c["l"] for c in opening)

    trade = None
    for c in done:
        if c["t"] < range_end:
            continue
        closed_at = c["t"] + step
        if trade is None:
            if closed_at >= exit_time:
                return None
            if c["c"] > high:
                side, sl = "BUY", low
            elif c["c"] < low:
                side, sl = "SELL", high
            else:
                continue
            entry = c["c"]
            sign = 1 if side == "BUY" else -1
            trade = {"side": side, "entry": entry, "sl": sl, "sign": sign,
                     "target": entry + (entry - sl) * TARGET_RR,
                     "time": closed_at, "exit": None}
            continue
        buy = trade["side"] == "BUY"
        hit_sl = c["l"] <= trade["sl"] if buy else c["h"] >= trade["sl"]
        hit_tg = c["h"] >= trade["target"] if buy else c["l"] <= trade["target"]
        price = reason = None
        if hit_sl: # एक ही कैंडल में दोनों लगें तो SL मानो
            gap = c["o"] < trade["sl"] if buy else c["o"] > trade["sl"]
            price, reason = (c["o"] if gap else trade["sl"]), "SL"
        elif hit_tg:
            price, reason = trade["target"], "TARGET"
        elif closed_at >= exit_time:
            price, reason = c["c"], "TIME EXIT"
        if reason:
            trade.update(exit=price, reason=reason, exit_at=closed_at,
                         points=(price - trade["entry"]) * trade["sign"])
            break
    return trade


def send(text):
    r = requests.post(
        f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN']}/sendMessage",
        json={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text}, timeout=30)
    if not r.ok:
        raise RuntimeError(f"Telegram error {r.status_code}: {r.json().get('description')}")


def save_trade(day, name, t):
    new = not os.path.exists(TRADES_FILE)
    with open(TRADES_FILE, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["date", "name", "side", "entry", "exit", "reason", "points"])
        w.writerow([day, name, t["side"], t["entry"], round(t["exit"], 2),
                    t["reason"], round(t["points"], 2)])


def main():
    now = datetime.now(IST)
    if now.weekday() >= 5:
        return
    token = os.environ["UPSTOX_TOKEN"]
    state = {}
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as f:
            state = json.load(f)
    day = str(now.date())
    sent = set(state.get(day, []))

    instruments = [("NIFTY", "NSE_INDEX|Nifty 50", NSE),
                   ("BANK NIFTY", "NSE_INDEX|Nifty Bank", NSE)]
    errors = []
    try:
        raw = requests.get(MCX_URL, timeout=60)
        raw.raise_for_status()
        rows = json.loads(gzip.decompress(raw.content))
        for name, symbol in [("CRUDE OIL", "CRUDEOIL"), ("GOLD", "GOLD"),
                             ("NATURAL GAS", "NATURALGAS")]:
            key = mcx_future(rows, symbol, now.date())
            if key:
                instruments.append((name, key, MCX))
            else:
                errors.append(f"{name}: contract नहीं मिला")
    except Exception as e:
        errors.append(f"MCX list: {e}")

    for name, key, session in instruments:
        try:
            t = orb_trade(candles(key, token), session, now)
            if not t:
                continue
            if f"{name}|in" not in sent:
                icon = "🟢" if t["side"] == "BUY" else "🔴"
                send(f"📝 PAPER {icon} {t['side']} {name}\n"
                     f"सिग्नल समय: {t['time']:%H:%M}\n"
                     f"Entry: {t['entry']:.2f}\nSL: {t['sl']:.2f}\n"
                     f"Target: {t['target']:.2f}")
                sent.add(f"{name}|in")
            if t["exit"] is not None and f"{name}|out" not in sent:
                send(f"📝 PAPER बंद: {name} ({t['reason']})\n"
                     f"समय: {t['exit_at']:%H:%M}\nExit: {t['exit']:.2f}\n"
                     f"Points: {t['points']:+.2f}")
                save_trade(day, name, t)
                sent.add(f"{name}|out")
        except Exception as e:
            errors.append(f"{name}: {e}")

    with open(STATE_FILE, "w") as f:
        json.dump({day: sorted(sent)}, f, ensure_ascii=False)
    if errors:
        print("\n".join(errors))
        raise SystemExit(1) # GitHub में run लाल दिखेगा


if __name__ == "__main__":
    main()

