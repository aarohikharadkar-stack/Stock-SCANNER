"""
TradingView indicators (OD Unified + KN Smart TP SL) -> Python -> Telegram
"""
import json
import os
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests

# ================= SETTINGS =================
TIMEFRAMES = ["15m", "1h"]
TIMEFRAME = TIMEFRAMES[0]     # code खुद बदलता है
SEND_SELL = False             # SELL अलर्ट भी चाहिए तो True करें
ONCE_PER_DAY = True           # एक स्टॉक का BUY, हर timeframe पर दिन में एक बार
USE_KN = True      # EMA 5/13 crossover
USE_OD = True      # Range Filter + EMA ribbon
MIN_SCORE = 0      # सिर्फ मज़बूत सिग्नल चाहिए तो 6 करें

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
STATE_FILE = "sent.json"
IST = ZoneInfo("Asia/Kolkata")

# ================= SYMBOLS (Yahoo Finance) =================
def nse(names):
    return {n: n + ".NS" for n in names.split()}

WATCHLIST = {
    "INDEX": {
        "NIFTY 50": "^NSEI", "BANK NIFTY": "^NSEBANK", "SENSEX": "^BSESN",
        "FIN SERVICE": "NIFTY_FIN_SERVICE.NS", "MIDCAP SELECT": "NIFTY_MID_SELECT.NS",
        "NIFTY FMCG": "^CNXFMCG", "NIFTY ENERGY": "^CNXENERGY", "NIFTY METAL": "^CNXMETAL",
        "NIFTY REALTY": "^CNXREALTY", "NIFTY PHARMA": "^CNXPHARMA", "NIFTY AUTO": "^CNXAUTO",
        "NIFTY IT": "^CNXIT", "PSU BANK": "^CNXPSUBANK", "PRIVATE BANK": "NIFTY_PVT_BANK.NS",
    },
    "MIDCAP SELECT": nse("LUPIN BHEL SUZLON SRF POLICYBZR AUROPHARMA INDIANB SWIGGY"),
    "FMCG": nse("HINDUNILVR ITC NESTLEIND BRITANNIA TATACONSUM DABUR"),
    "ENERGY": nse("RELIANCE ONGC NTPC POWERGRID BPCL IOC COALINDIA"),
    "METAL": nse("TATASTEEL JSWSTEEL HINDALCO VEDL JINDALSTEL SAIL"),
    "REALTY": nse("DLF GODREJPROP OBEROIRLTY PRESTIGE LODHA"),
    "CEMENT": nse("ULTRACEMCO SHREECEM AMBUJACEM ACC DALBHARAT"),
    "PHARMA": nse("SUNPHARMA CIPLA DRREDDY DIVISLAB LUPIN AUROPHARMA"),
    "PSU BANK": nse("SBIN BANKBARODA PNB CANBK UNIONBANK"),
    "PRIVATE BANK": nse("HDFCBANK ICICIBANK KOTAKBANK AXISBANK INDUSINDBK FEDERALBNK IDFCFIRSTB RBLBANK BANDHANBNK YESBANK"),
    "FIN SERVICE": nse("BAJFINANCE BAJAJFINSV SHRIRAMFIN CHOLAFIN HDFCLIFE SBILIFE"),
    "AUTO": nse("MARUTI M&M BAJAJ-AUTO EICHERMOT HEROMOTOCO TVSMOTOR TMPV"),
    "IT": nse("TCS INFY HCLTECH WIPRO TECHM PERSISTENT COFORGE"),
    # ध्यान दें: ये अंतरराष्ट्रीय (USD) भाव हैं, MCX के रुपये वाले नहीं
    "COMMODITY (USD)": {"CRUDE OIL": "CL=F", "NATURAL GAS": "NG=F", "GOLD": "GC=F"},
}

# ================= PINE जैसी गणना =================
def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()

def atr(df, n=14):
    pc = df["Close"].shift()
    tr = pd.concat([df["High"] - df["Low"], (df["High"] - pc).abs(),
                    (df["Low"] - pc).abs()], axis=1).max(axis=1)
    out = np.full(len(df), np.nan)
    if len(df) >= n:
        out[n - 1] = tr.iloc[:n].mean()
        for i in range(n, len(df)):
            out[i] = (out[i - 1] * (n - 1) + tr.iloc[i]) / n
    return pd.Series(out, index=df.index)

def cross_up(a, b):
    return (a > b) & (a.shift() <= b.shift())

def cross_down(a, b):
    return (a < b) & (a.shift() >= b.shift())

def cci(s, n):
    ma = s.rolling(n).mean()
    md = s.rolling(n).apply(lambda x: np.abs(x - x.mean()).mean(), raw=True)
    return (s - ma) / (0.015 * md)

def range_filter(close, smrng, length=50):
    c, r = close.to_numpy(), smrng.to_numpy()
    f = np.zeros(len(c))
    for i in range(len(c)):
        prev = f[i - 1] if i and not np.isnan(f[i - 1]) else 0.0
        if i < length:
            f[i] = c[i]
        elif c[i] > prev:
            f[i] = prev if c[i] - r[i] < prev else c[i] - r[i]
        else:
            f[i] = prev if c[i] + r[i] > prev else c[i] + r[i]
    return pd.Series(f, index=close.index)

def indicators(df):
    d = df.copy()
    c = d["Close"]
    for n in (5, 8, 13, 21, 34, 50, 55):
        d[f"e{n}"] = ema(c, n)
    d["atr"] = atr(d, 14)
    d["filt"] = range_filter(c, ema(d["atr"] * 3.5, 27))

    d["kn_buy"] = cross_up(d["e5"], d["e13"])
    d["kn_sell"] = cross_down(d["e5"], d["e13"])
    d["od_buy"] = (cross_up(c, d["filt"]) & (c > d["e50"])) | cross_up(d["e8"], d["e55"])
    d["od_sell"] = (cross_down(c, d["filt"]) & (c < d["e50"])) | cross_down(d["e8"], d["e55"])

    hlc3 = (d["High"] + d["Low"] + c) / 3
    for n in (5, 10, 15):
        d[f"cci{n}"] = cci(hlc3, n)
    d["hh20"] = d["High"].rolling(20).max().shift()
    d["ll20"] = d["Low"].rolling(20).min().shift()
    d["vavg"] = d["Volume"].rolling(20).mean().shift()
    return d

# ================= SCORE 0-10 (अलग से जोड़ा गया) =================
def score(x, side):
    buy = side == "BUY"
    above = (lambda a, b: a > b) if buy else (lambda a, b: a < b)
    pts, total = 0, 0

    def add(ok, w):
        nonlocal pts, total
        total += w
        pts += w if ok else 0

    add(above(x.Close, x.filt), 2)                                   # Range Filter
    add(above(x.Close, x.e50), 2)                                    # EMA 50 trend
    add(above(x.e8, x.e13) and above(x.e13, x.e21)
        and above(x.e21, x.e34) and above(x.e34, x.e55), 2)          # पूरा ribbon
    add(above(x.e5, x.e13), 1)                                       # KN trend
    add(all(above(v, 0) for v in (x.cci5, x.cci10, x.cci15)), 1)     # CBO
    breakout = x.Close > x.hh20 if buy else x.Close < x.ll20
    add(breakout, 1)                                                 # 20 candle high/low
    if x.vavg > 0 and x.Volume > 0:                                  # index में volume नहीं होता
        add(x.Volume > 1.5 * x.vavg, 1)
    return round(pts * 10 / total), bool(breakout)

# ================= DATA =================
def closed_only(df, symbol):
    """अधूरी (चालू) candle हटाएँ, ताकि सिग्नल repaint न हो"""
    last = df.index[-1]
    now = datetime.now(last.tzinfo or IST)
    if TIMEFRAME == "1d":
        hh, mm = (17, 0) if symbol.endswith("=F") else (15, 30)
        forming = last.date() == now.date() and (now.hour, now.minute) < (hh, mm)
    else:
        mins = {"5m": 5, "15m": 15, "1h": 60}[TIMEFRAME]
        end = last + timedelta(minutes=mins)
        if symbol.endswith((".NS", ".BO")) or symbol.startswith("^"):
            end = min(end, last.replace(hour=15, minute=30))
        forming = now < end
    return df.iloc[:-1] if forming else df

def fetch_all(symbols):
    """सभी symbols का data एक साथ (तेज़, और Yahoo कम block करता है)"""
    import yfinance as yf
    period = {"5m": "1mo", "15m": "60d", "1h": "1y", "1d": "2y"}[TIMEFRAME]
    raw = yf.download(symbols, period=period, interval=TIMEFRAME, group_by="ticker",
                      auto_adjust=False, progress=False, threads=True)
    out = {}
    for sym in symbols:
        try:
            df = raw[sym].dropna(subset=["Open", "High", "Low", "Close"])
            if len(df):
                if df.index.tz is not None:
                    df = df.tz_convert(IST)
                out[sym] = closed_only(df, sym)
        except KeyError:
            pass
    return out

def alert_window(symbol, now):
    """NSE/BSE: 9 AM से 4 PM | Crude, Gas, Gold: 9 AM से रात 12 बजे"""
    if now.weekday() >= 5:
        return False
    if symbol.endswith("=F"):
        return now.hour >= 9
    return 9 <= now.hour < 16

# ================= MESSAGE =================
def build_message(name, group, d, side, sources):
    x = d.iloc[-1]
    s, breakout = score(x, side)
    if s < MIN_SCORE:
        return None
    sign = 1 if side == "BUY" else -1
    price, risk = x.Close, x.atr * 1.5
    head = "🟢🟢 BUY" if side == "BUY" else "🔴🔴 SELL"
    lines = [
        f"{head} — {name}",
        f"Group: {group} | TF: {TIMEFRAME}",
        f"Price: {price:,.2f}",
        f"🎯 Target 1: {price + sign * risk:,.2f}",
        f"🎯 Target 2: {price + sign * risk * 2:,.2f}",
        f"🎯 Target 3: {price + sign * risk * 3:,.2f}",
        f"🛑 Stop Loss: {price - sign * risk:,.2f}",
        f"⭐ {side} Score: {s}/10",
    ]
    if breakout:
        lines.append("🚀 20 candle का High टूटा" if side == "BUY" else "⚠️ 20 candle का Low टूटा")
    lines.append(f"Signal: {' + '.join(sources)}")
    lines.append(f"Candle: {d.index[-1]:%d-%b %H:%M}")
    return "\n".join(lines)

def send(text):
    if not BOT_TOKEN or not CHAT_ID:
        print(text, "\n")
        return True
    for _ in range(3):
        r = requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                          data={"chat_id": CHAT_ID, "text": text}, timeout=20)
        if r.status_code == 429:
            time.sleep(r.json().get("parameters", {}).get("retry_after", 5) + 1)
            continue
        if not r.ok:
            print("Telegram error:", r.status_code, r.text)
        return r.ok
    return False

MAX_AGE = timedelta(minutes=45)   # इससे पुराने सिग्नल नहीं भेजने
RUN_FOR = timedelta(0)   # एक बार जाँचकर बंद (GitHub के मुफ़्त मिनट बचाने के लिए)

def fresh_signals(d):
    """BUY के बाद दूसरा BUY तभी, जब बीच में SELL आया हो"""
    last, out = None, {}
    for i, x in enumerate(d.itertuples()):
        buy = bool((USE_KN and x.kn_buy) or (USE_OD and x.od_buy))
        sell = bool((USE_KN and x.kn_sell) or (USE_OD and x.od_sell))
        if buy == sell:
            continue
        side = "BUY" if buy else "SELL"
        if side != last:
            out[i] = side
        last = side
    return out

def scan(sent):
    global TIMEFRAME
    for tf in TIMEFRAMES:
        TIMEFRAME = tf
        try:
            scan_one(sent)
        except Exception as e:
            print(tf, "scan error:", e, flush=True)

def scan_one(sent):
    now = datetime.now(IST)
    jobs, seen = [], set()
    for group, items in WATCHLIST.items():
        for name, symbol in items.items():
            if symbol not in seen and alert_window(symbol, now):
                seen.add(symbol)
                jobs.append((group, name, symbol))
    if not jobs:
        return
    data = fetch_all([j[2] for j in jobs])
    failed, count = [], 0

    for group, name, symbol in jobs:
        try:
            df = data.get(symbol)
            if df is None or len(df) < 100:
                failed.append(name)
                continue
            d = indicators(df)
            signals = fresh_signals(d)
            mins = {"15m": 15, "1h": 60}[TIMEFRAME]
            for i in range(len(d) - 4, len(d)):
                side = signals.get(i)
                if side is None or (side == "SELL" and not SEND_SELL):
                    continue
                x, t = d.iloc[i], d.index[i]
                if datetime.now(IST) - (t + timedelta(minutes=mins)) > MAX_AGE:
                    continue
                stamp = t.date().isoformat() if ONCE_PER_DAY else t.isoformat()
                key = f"{symbol}|{TIMEFRAME}|{stamp}|{side}"
                if key in sent:
                    continue
                k = side.lower()
                sources = []
                if USE_KN and x[f"kn_{k}"]:
                    sources.append("KN EMA 5/13")
                if USE_OD and x[f"od_{k}"]:
                    sources.append("OD Range Filter")
                msg = build_message(name, group, d.iloc[:i + 1], side, sources)
                if msg and send(msg):
                    sent.append(key)
                    count += 1
                    time.sleep(1.2)
        except Exception as e:
            print(name, "error:", e)
            failed.append(name)

    with open(STATE_FILE, "w") as f:
        json.dump(sent[-6000:], f)
    print(f"{now:%H:%M} {TIMEFRAME} Signals: {count} | Failed: {len(failed)}/{len(jobs)} {failed}", flush=True)

def main():
    try:
        with open(STATE_FILE) as f:
            sent = json.load(f)
    except (OSError, ValueError):
        sent = []
    start = datetime.now(IST)
    while True:
        try:
            scan(sent)
        except Exception as e:
            print("scan error:", e, flush=True)
        now = datetime.now(IST)
        # रात 12 बजे के बाद या सप्ताहांत में बंद
        if now.date() != start.date() or now.weekday() >= 5 or now - start > RUN_FOR:
            break
        # अगली 5 मिनट की candle बंद होने के 20 सेकंड बाद
        wait = 300 - (now.minute % 5 * 60 + now.second) + 20
        time.sleep(wait)

if __name__ == "__main__":
    main()
