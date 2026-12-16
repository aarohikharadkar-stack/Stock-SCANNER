"""15m और 1h BUY/SELL अलर्ट - 'Custom Bounded Oscillator' (CBO): तीनों lines merge = BUY।"""
import io
import os
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")

# ===== CBO settings =====
LENGTHS = (5, 10, 15)          # Blue, Red, Green
UPPER, LOWER = 0.0, -100.0
MERGE_GAP = 1.0                # lines में इतना या कम फ़र्क = merge
MIN_CANDLES = 50

# नाम: (मिनट, पहली बार कितना इतिहास)
TIMEFRAMES = {"15m": (15, "60d"), "1h": (60, "180d")}
BATCH = 100

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID")


def cci(src, n):
    """Pine ta.cci जैसा।"""
    mean = src.rolling(n).mean()
    dev = src.rolling(n).apply(lambda w: np.abs(w - w.mean()).mean(), raw=True)
    return (src - mean) / (0.015 * dev.replace(0, np.nan))


def signals(df):
    """हर candle के लिए (buy, level): तीनों lines जिस candle पर पहली बार merge हों।"""
    src = (df["High"] + df["Low"] + df["Close"]) / 3
    lines = pd.concat([cci(src, n).clip(LOWER, UPPER) for n in LENGTHS], axis=1)
    spread = lines.max(axis=1, skipna=False) - lines.min(axis=1, skipna=False)
    merged = spread <= MERGE_GAP
    buy = merged & (spread.shift() > MERGE_GAP)
    return buy, lines.mean(axis=1)


def send(text):
    for _ in range(5):
        r = requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                          data={"chat_id": CHAT_ID, "text": text}, timeout=30)
        if r.ok:
            time.sleep(1.1)
            return
        if r.status_code != 429:
            break
        time.sleep(r.json().get("parameters", {}).get("retry_after", 5) + 1)
    print("Telegram error:", r.status_code, r.text)


def send_lines(title, lines):
    msg = title
    for line in lines:
        if len(msg) + len(line) > 3800:
            send(msg)
            msg = title
        msg += "\n" + line
    send(msg)


def symbols():
    """NSE के सभी cash shares (F&O, Nifty 50/100, smallcap इसी में हैं)।"""
    try:
        r = requests.get("https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv",
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
        r.raise_for_status()
        table = pd.read_csv(io.StringIO(r.text))
    except Exception as e:
        print("NSE list नहीं मिली, symbols.csv पढ़ रहे हैं:", e)
        table = pd.read_csv("symbols.csv")
    return [s.strip() + ".NS" for s in table["SYMBOL"]]


def download(syms, interval, period):
    out = {}
    for i in range(0, len(syms), BATCH):
        part = syms[i:i + BATCH]
        try:
            data = yf.download(part, interval=interval, period=period, group_by="ticker",
                               auto_adjust=False, threads=True, progress=False)
        except Exception as e:
            print("download error:", e)
            continue
        for s in part:
            try:
                d = data[s][["High", "Low", "Close"]].dropna()
            except KeyError:
                continue
            if len(d):
                d.index = d.index.tz_convert(IST)
                out[s] = d
        time.sleep(1)
    return out


def scan(tf, syms, cache, sent, start, end):
    minutes, period = TIMEFRAMES[tf]
    missing = [s for s in syms if s not in cache]
    cache.update(download(missing, tf, period))
    fresh = download([s for s in syms if s not in missing], tf, "5d")
    for s, d in fresh.items():
        d = pd.concat([cache[s], d])
        cache[s] = d[~d.index.duplicated(keep="last")].sort_index()

    now = datetime.now(IST)
    buys = []
    for s, d in [(x, cache[x]) for x in syms if x in cache]:
        close_time = d.index + timedelta(minutes=minutes)
        day_end = d.index.normalize() + timedelta(hours=15, minutes=30)
        close_time = close_time.where(close_time < day_end, day_end)
        done = close_time <= now  # सिर्फ़ बंद हो चुकी candles
        d, close_time = d[done], close_time[done]
        if len(d) <= MIN_CANDLES:
            continue
        d, close_time = d.iloc[-200:], close_time[-200:]  # तेज़ calculation
        buy, level = signals(d)
        for i in range(len(d) - 3, len(d)):
            t = close_time[i]
            if not (start < t <= end) or now - t > timedelta(minutes=40):
                continue
            if buy.iloc[i] and (tf, s, t) not in sent:
                sent.add((tf, s, t))
                buys.append(f"🟢 {s[:-3]} ₹{d['Close'].iloc[i]:.2f} | merge {level.iloc[i]:.0f} | {t:%H:%M}")
    if buys:
        send_lines(f"BUY signal ({tf})", buys)
    print(now.strftime("%H:%M"), tf, "stocks:", len(cache), "buy:", len(buys))


def main():
    if not TOKEN or not CHAT_ID:
        raise SystemExit("Telegram secrets नहीं मिले")
    now = datetime.now(IST)

    def at(h, m):
        return now.replace(hour=h, minute=m, second=0, microsecond=0)

    if os.getenv("MANUAL") == "true":
        send("✅ Intraday alert bot जुड़ गया है।")

    morning = now < at(11, 0)
    start, end = (at(9, 15), at(12, 30)) if morning else (at(12, 30), at(16, 0))
    if now.weekday() > 4 or now > end + timedelta(minutes=30):
        print("Market का समय नहीं है")
        return

    syms = symbols()
    cache = {tf: {} for tf in TIMEFRAMES}
    sent = set()
    for tf, (_, period) in TIMEFRAMES.items():
        cache[tf].update(download(syms, tf, period))
    got = len(cache["15m"])
    send(f"📡 Scan शुरू: {got}/{len(syms)} stocks का data मिला।")

    # छुट्टी वाले दिन रुक जाओ
    while datetime.now(IST) < at(9, 31):
        time.sleep(30)
    check = download(["RELIANCE.NS"], "15m", "1d").get("RELIANCE.NS")
    if check is None or check.index[-1].date() != now.date():
        print("आज का data नहीं है (छुट्टी या Yahoo की दिक्कत)")
        return

    while True:
        t = datetime.now(IST)
        if t > start:
            # 200-200 stocks में scan, ताकि अलर्ट जल्दी पहुँचें
            for i in range(0, len(syms), 200):
                for tf in TIMEFRAMES:
                    scan(tf, syms[i:i + 200], cache[tf], sent, start, end)
        if datetime.now(IST) > end + timedelta(minutes=8):
            break
        # अगली 15 मिनट candle बंद होने के 1 मिनट बाद
        t = datetime.now(IST)
        nxt = t.replace(second=0, microsecond=0) + timedelta(minutes=15 - t.minute % 15 + 1)
        time.sleep((nxt - t).total_seconds())


if __name__ == "__main__":
    main()
