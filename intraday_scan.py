"""
Intraday Scanner (15 मिनट की कैंडल)
Volume + EMA + RSI + Range Filter + VWAP पर आधारित स्ट्रेटेजी।
"""
import os
import sys
from datetime import timedelta

import numpy as np
import pandas as pd
import requests
import yfinance as yf

TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

# ================= सेटिंग (यहाँ बदल सकते हैं) =================
INTERVAL = "15m"
EMA_FAST, EMA_SLOW = 20, 50
RSI_PERIOD = 14
RSI_LONG = (55, 75)        # Buy के लिए RSI की रेंज
RSI_SHORT = (25, 45)       # Sell के लिए RSI की रेंज
VOL_MULT = 1.5             # वॉल्यूम औसत से कितना गुना ज़्यादा हो
VOL_AVG_BARS = 20

RF_MULT = 2.0              # Range Filter का साइज़ (ATR का गुना)
RF_PERIOD = 14
RF_SMOOTH = 14

SL_ATR = 1.5               # Stop Loss = 1.5 x ATR
TARGET_RR = 2.0            # Target = 1:2
MAX_AGE_MIN = 25           # इससे पुरानी कैंडल का सिग्नल नहीं भेजेंगे
# ===============================================================


def send(msg):
    requests.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        json={"chat_id": CHAT_ID, "text": msg},
        timeout=20,
    )


def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def rma(s, n):
    return s.ewm(alpha=1 / n, adjust=False).mean()


def range_filter(close, smooth_range):
    c, sr = close.values, smooth_range.values
    f = np.zeros(len(c))
    f[0] = c[0]
    for i in range(1, len(c)):
        p = f[i - 1]
        if c[i] > p:
            f[i] = p if c[i] - sr[i] < p else c[i] - sr[i]
        else:
            f[i] = p if c[i] + sr[i] > p else c[i] + sr[i]
    return pd.Series(f, index=close.index)


def analyze(df):
    close, high, low, vol = df["Close"], df["High"], df["Low"], df["Volume"]

    e_fast, e_slow = ema(close, EMA_FAST), ema(close, EMA_SLOW)

    prev = close.shift(1)
    tr = pd.concat(
        [high - low, (high - prev).abs(), (low - prev).abs()], axis=1
    ).max(axis=1)
    atr = rma(tr, 14)

    delta = close.diff()
    gain = rma(delta.clip(lower=0), RSI_PERIOD)
    loss = rma((-delta).clip(lower=0), RSI_PERIOD)
    rsi = 100 - 100 / (1 + gain / loss.replace(0, np.nan))

    tp = (high + low + close) / 3
    day = df.index.date
    vwap = (tp * vol).groupby(day).cumsum() / vol.groupby(day).cumsum()

    filt = range_filter(close, ema(rma(tr, RF_PERIOD) * RF_MULT, RF_SMOOTH))
    vol_ratio = vol / vol.rolling(VOL_AVG_BARS).mean().shift(1)

    long_all = (
        (close > e_fast) & (e_fast > e_slow) & (close > vwap)
        & (close > filt) & (filt > filt.shift(1))
        & rsi.between(*RSI_LONG) & (vol_ratio >= VOL_MULT)
    )
    short_all = (
        (close < e_fast) & (e_fast < e_slow) & (close < vwap)
        & (close < filt) & (filt < filt.shift(1))
        & rsi.between(*RSI_SHORT) & (vol_ratio >= VOL_MULT)
    )

    # सिर्फ नया सिग्नल (पिछली कैंडल पर शर्तें पूरी नहीं थीं)
    return pd.DataFrame({
        "close": close, "atr": atr, "rsi": rsi, "vol_ratio": vol_ratio,
        "long": long_all & ~long_all.shift(1, fill_value=False),
        "short": short_all & ~short_all.shift(1, fill_value=False),
    })


def main():
    if "--test" in sys.argv:
        send("✅ Intraday Scanner चालू है। टेस्ट मैसेज सफल।")
        return

    with open("intraday_stocks.txt" ) as f:
        stocks = [s.strip() for s in f if s.strip()]

    raw = yf.download(
        [f"{s}.NS" for s in stocks], period="30d", interval=INTERVAL,
        group_by="ticker", progress=False, auto_adjust=False, threads=True,
    )

    buys, sells = [], []
    for s in stocks:
        try:
            df = raw[f"{s}.NS"].dropna()
            if len(df) < 120:
                continue
            now = pd.Timestamp.now(tz=df.index.tz)
            step = timedelta(minutes=15)

            if df.index[-1] + step > now:      # चालू कैंडल हटाएँ
                df = df.iloc[:-1]
            last = df.index[-1]
            if now - (last + step) > timedelta(minutes=MAX_AGE_MIN):
                continue                        # पुराना डेटा / छुट्टी
            if last.hour == 9 and last.minute == 15:
                continue                        # पहली कैंडल छोड़ दें

            a = analyze(df).iloc[-1]
            risk = SL_ATR * a["atr"]
            item = dict(s=s, price=a["close"], rsi=a["rsi"], vr=a["vol_ratio"], risk=risk)
            if a["long"]:
                buys.append(item)
            if a["short"]:
                sells.append(item)
        except Exception as e:
            print(f"{s} error: {e}")

    def block(icon, name, items, sign):
        if not items:
            return ""
        out = f"{icon} {name}\n"
        for i in sorted(items, key=lambda x: -x["vr"]):
            sl = i["price"] - sign * i["risk"]
            tg = i["price"] + sign * i["risk"] * TARGET_RR
            out += (f"\n{i['s']}  @ {i['price']:.2f}\n"
                    f"SL {sl:.2f} | Target {tg:.2f}\n"
                    f"RSI {i['rsi']:.0f} | Volume {i['vr']:.1f}x\n")
        return out + "\n"

    msg = block("🟢", "BUY (Intraday 15m)", buys, 1) + block("🔴", "SELL (Intraday 15m)", sells, -1)
    if msg:
        send("📊 Intraday Scan\n\n" + msg.strip())
    print(f"Done. {len(buys)} buy, {len(sells)} sell.")


if __name__ == "__main__":
    main()
  
