
"""
3 मिनट Option अलर्ट (सिर्फ़ आपके इंडिकेटर): BUY -> CALL, SELL -> PUT
Data सीधे Upstox से। signal_scanner.py और option_scanner.py इसी folder में रहें।
"""
import time
from datetime import datetime, timedelta
from urllib.parse import quote

import pandas as pd
import requests

import option_scanner as o
import signal_scanner as s

TF = 3 # मिनट
RUN_FOR = timedelta(hours=5, minutes=40)
MAX_AGE = timedelta(minutes=8) # इससे पुराना सिग्नल नहीं भेजना
NICE = {"NIFTY 50": "NIFTY 50 (Index)", "BANK NIFTY": "BANKNIFTY (Index)",
        "SENSEX": "SENSEX (Index)", "FIN SERVICE": "FINNIFTY (Index)",
        "MIDCAP SELECT": "MIDCPNIFTY (Index)"}
o.latest_zones = lambda d: "" # Order Block lines बंद

def get_candles(path):
    r = requests.get("https://api.upstox.com/v3" + path, timeout=20, headers={
        "Accept": "application/json", "Authorization": f"Bearer {o.TOKEN}"})
    if r.status_code == 401:
        raise PermissionError("Upstox token गलत है या expire हो गया")
    r.raise_for_status()
    time.sleep(0.15)
    return (r.json().get("data") or {}).get("candles") or []

history = {}

def candles(key):
    k, today = quote(key, safe=""), datetime.now(s.IST).date()
    if key not in history: # पुराना data एक ही बार
        history[key] = get_candles(
            f"/historical-candle/{k}/minutes/{TF}/{today}/{today - timedelta(days=10)}")
    rows = history[key] + get_candles(f"/historical-candle/intraday/{k}/minutes/{TF}")
    if not rows:
        return None
    df = pd.DataFrame([c[:6] for c in rows],
                      columns=["Time", "Open", "High", "Low", "Close", "Volume"])
    df.index = pd.to_datetime(df.pop("Time"), utc=True).dt.tz_convert(s.IST)
    df = df[~df.index.duplicated(keep="last")].sort_index()
    return df[df.index + pd.Timedelta(minutes=TF) <= datetime.now(s.IST)] # सिर्फ़ पूरी candle

def watch_list():
    """(नाम, symbol, Upstox key, commodity)"""
    stocks, rows = o.stock_keys(), o.mcx_rows()
    out, seen = [], set()
    for items in s.WATCHLIST.values():
        for name, symbol in items.items():
            commodity = o.MCX_NAMES.get(symbol)
            if commodity:
                key = o.mcx_future(rows, commodity)
            else:
                key = o.INDEX_KEYS.get(symbol) or stocks.get(symbol)
            if key and key not in seen:
                seen.add(key)
                out.append((NICE.get(name, name), symbol, key, commodity))
    return out, rows

def scan(items, rows, sent):
    now = datetime.now(s.IST)
    minute = now.hour * 60 + now.minute
    count = 0
    for name, symbol, key, commodity in items:
        is_open = (9 * 60 <= minute <= 23 * 60 + 40) if commodity else (9 * 60 + 15 <= minute <= 15 * 60 + 36)
        if not is_open:
            continue
        try:
            df = candles(key)
            if df is None or len(df) < 100:
                continue
            d = s.indicators(df)
            signals = s.fresh_signals(d)
            for i in range(len(d) - 2, len(d)):
                side, t = signals.get(i), d.index[i]
                if side is None or datetime.now(s.IST) - (t + timedelta(minutes=TF)) > MAX_AGE:
                    continue
                state = f"3M|{symbol}|{t.isoformat()}|{side}"
                if state in sent:
                    continue
                opt = o.pick_mcx(rows, commodity, side) if commodity else o.pick_option(key, side)
                if opt and s.send(o.message(name, side, opt, d.iloc[:i + 1])):
                    sent.add(state)
                    count += 1
                    time.sleep(1.1)
        except PermissionError:
            raise
        except Exception as e:
            print(name, "error:", e)
    print(f"{now:%H:%M} alerts: {count}", flush=True)

def main():
    if not o.TOKEN:
        raise SystemExit("UPSTOX_ANALYTICS_TOKEN नहीं मिला")
    s.TIMEFRAME = f"{TF}m"
    start, sent = datetime.now(s.IST), set()
    items, rows = watch_list()
    print("Symbols:", len(items), flush=True)
    while True:
        try:
            scan(items, rows, sent)
        except PermissionError as e:
            s.send(f"⚠️ {e}")
            raise SystemExit(1)
        now = datetime.now(s.IST)
        if now.date() != start.date() or now.weekday() >= 5 or now - start > RUN_FOR \
                or now.hour * 60 + now.minute > 23 * 60 + 40:
            break
        time.sleep(TF * 60 - (now.minute % TF * 60 + now.second) + 8)

if __name__ == "__main__":
    main()
    
