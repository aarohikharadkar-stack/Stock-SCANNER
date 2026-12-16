"""5 मिनट अलर्ट: 'Observation Levels (Entry SL T1 T2 T3)' Pine indicator के नियम।"""
import html
import os
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")

# ===== Pine Script वाली settings =====
ST_LEN, ST_MULT = 10, 3.0
ATR_LEN, SL_MULT = 14, 1.5
RR = (1.0, 2.0, 3.0)
COOLDOWN = 5
MINUTES = 5

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID")

# ===== Stocks (NSE symbol)। नाम जोड़ने या हटाने के लिए यहीं बदलें =====
GROUPS = {
    "Nifty 50": "ADANIENT ADANIPORTS APOLLOHOSP ASIANPAINT AXISBANK BAJAJ-AUTO BAJFINANCE "
                "BAJAJFINSV BEL BHARTIARTL CIPLA COALINDIA DRREDDY EICHERMOT ETERNAL GRASIM "
                "HCLTECH HDFCBANK HDFCLIFE HINDALCO HINDUNILVR ICICIBANK ITC INFY INDIGO "
                "JSWSTEEL JIOFIN KOTAKBANK LT M&M MARUTI MAXHEALTH NTPC NESTLEIND ONGC "
                "POWERGRID RELIANCE SBILIFE SHRIRAMFIN SBIN SUNPHARMA TCS TATACONSUM TMPV "
                "TATASTEEL TECHM TITAN TRENT ULTRACEMCO WIPRO",
    "Midcap Select": "AUBANK ASHOKLEY AUROPHARMA BHARATFORG BHEL COFORGE COLPAL CUMMINSIND "
                     "DIXON FEDERALBNK GODREJPROP HINDPETRO IDFCFIRSTB INDHOTEL INDUSTOWER "
                     "LUPIN MARICO MPHASIS MUTHOOTFIN PERSISTENT PIIND POLYCAB SRF SUPREMEIND UPL",
    "Energy": "RELIANCE NTPC POWERGRID ONGC COALINDIA IOC BPCL HINDPETRO GAIL TATAPOWER "
              "ADANIGREEN ADANIENSOL ADANIPOWER JSWENERGY NHPC SJVN TORNTPOWER OIL PETRONET IGL MGL",
    "FMCG": "HINDUNILVR ITC NESTLEIND BRITANNIA TATACONSUM VBL DABUR GODREJCP MARICO COLPAL "
            "UNITDSPR UBL RADICO EMAMILTD PATANJALI",
    "Financial Services": "HDFCBANK ICICIBANK SBIN AXISBANK KOTAKBANK BAJFINANCE BAJAJFINSV "
                          "SHRIRAMFIN JIOFIN HDFCLIFE SBILIFE ICICIGI ICICIPRULI HDFCAMC "
                          "CHOLAFIN MUTHOOTFIN PFC RECLTD BSE SBICARD",
    "Metal": "TATASTEEL JSWSTEEL HINDALCO VEDL JINDALSTEL SAIL NMDC NATIONALUM HINDZINC "
             "HINDCOPPER APLAPOLLO JSL WELCORP ADANIENT LLOYDSME",
    "Bank": "HDFCBANK ICICIBANK SBIN AXISBANK KOTAKBANK INDUSINDBK BANKBARODA PNB CANBK "
            "UNIONBANK FEDERALBNK IDFCFIRSTB AUBANK YESBANK",
    "Private Bank": "HDFCBANK ICICIBANK AXISBANK KOTAKBANK INDUSINDBK FEDERALBNK IDFCFIRSTB "
                    "BANDHANBNK RBLBANK YESBANK",
    "PSU Bank": "SBIN BANKBARODA PNB CANBK UNIONBANK INDIANB BANKINDIA IOB CENTRALBK UCOBANK "
                "MAHABANK PSB",
    "Realty": "DLF GODREJPROP LODHA OBEROIRLTY PRESTIGE PHOENIXLTD BRIGADE SOBHA "
              "SIGNATURE ANANTRAJ",
    "Cement": "ULTRACEMCO GRASIM AMBUJACEM SHREECEM ACC DALBHARAT JKCEMENT RAMCOCEM JKLAKSHMI "
              "INDIACEM NUVOCO STARCEMENT BIRLACORPN",
    "Pharma": "SUNPHARMA CIPLA DRREDDY DIVISLAB LUPIN AUROPHARMA TORNTPHARM ZYDUSLIFE ALKEM "
              "MANKIND GLENMARK BIOCON LAURUSLABS IPCALAB ABBOTINDIA AJANTPHARM GLAND",
    "Auto": "M&M MARUTI TMPV TMCV BAJAJ-AUTO EICHERMOT HEROMOTOCO TVSMOTOR ASHOKLEY BHARATFORG "
            "BOSCHLTD MOTHERSON EXIDEIND TIINDIA",
    "IT": "TCS INFY HCLTECH WIPRO TECHM LTM PERSISTENT COFORGE MPHASIS OFSS",
}
# हर stock सिर्फ़ एक बार
STOCKS = sorted({s for names in GROUPS.values() for s in names.split()})


def ema(x, n):
    return x.ewm(span=n, adjust=False).mean()


def rma(x, n):
    """Pine ta.rma: पहले n का SMA, फिर smoothing।"""
    v = x.to_numpy(float)
    out = np.full(len(v), np.nan)
    start = int(np.argmax(~np.isnan(v))) if (~np.isnan(v)).any() else len(v)
    if len(v) - start >= n:
        i0 = start + n - 1
        out[i0] = v[start:i0 + 1].mean()
        for i in range(i0 + 1, len(v)):
            out[i] = out[i - 1] + (v[i] - out[i - 1]) / n
    return pd.Series(out, index=x.index)


def true_range(df):
    prev = df["Close"].shift()
    return pd.concat([df["High"] - df["Low"], (df["High"] - prev).abs(),
                      (df["Low"] - prev).abs()], axis=1).max(axis=1)


def direction(df):
    """Pine ta.supertrend की दिशा: -1 = तेज़ी, 1 = मंदी।"""
    atr = rma(true_range(df), ST_LEN).to_numpy()
    c = df["Close"].to_numpy(float)
    mid = ((df["High"] + df["Low"]) / 2).to_numpy(float)
    up, low = mid + ST_MULT * atr, mid - ST_MULT * atr
    d = np.ones(len(c))
    for i in range(1, len(c)):
        pl = 0.0 if np.isnan(low[i - 1]) else low[i - 1]
        pu = 0.0 if np.isnan(up[i - 1]) else up[i - 1]
        if not (low[i] > pl or c[i - 1] < pl):
            low[i] = pl
        if not (up[i] < pu or c[i - 1] > pu):
            up[i] = pu
        if np.isnan(atr[i - 1]):
            d[i] = 1
        elif d[i - 1] == 1:
            d[i] = -1 if c[i] > up[i] else 1
        else:
            d[i] = 1 if c[i] < low[i] else -1
    return d


def events(df):
    """हर candle के events: (candle number, नाम, side, levels)।"""
    d = direction(df)
    atr = rma(true_range(df), ATR_LEN).to_numpy()
    h, l, c = (df[k].to_numpy(float) for k in ("High", "Low", "Close"))
    out, last, side, lv, hit = [], -1000, 0, None, set()
    for i in range(1, len(c)):
        buy = d[i] < 0 and d[i - 1] > 0
        sell = d[i] > 0 and d[i - 1] < 0
        if (buy or sell) and i - last >= COOLDOWN and not np.isnan(atr[i]):
            last, side, hit = i, 1 if buy else -1, set()
            risk = atr[i] * SL_MULT
            lv = [c[i], c[i] - side * risk] + [c[i] + side * risk * r for r in RR]
            out.append((i, "BUY" if buy else "SELL", side, lv))
            continue
        if not side:
            continue
        for n, name in enumerate(("T1", "T2", "T3"), start=2):
            if name not in hit and (h[i] >= lv[n] if side == 1 else l[i] <= lv[n]):
                hit.add(name)
                out.append((i, name, side, lv))
        if "SL" not in hit and (l[i] <= lv[1] if side == 1 else h[i] >= lv[1]):
            hit.add("SL")
            out.append((i, "SL", side, lv))
    return out


def extras(df):
    """RSI, VWAP, MACD, Volume (सिर्फ़ जानकारी, signal पर असर नहीं)।"""
    c, v = df["Close"], df["Volume"]
    diff = c.diff()
    gain = rma(diff.clip(lower=0).where(diff.notna()), 14)
    loss = rma((-diff).clip(lower=0).where(diff.notna()), 14)
    rsi = 100 - 100 / (1 + gain / loss)
    day = df.index.date
    src = (df["High"] + df["Low"] + c) / 3
    vwap = (src * v).groupby(day).cumsum() / v.groupby(day).cumsum()
    macd = ema(c, 12) - ema(c, 26)
    return pd.DataFrame({"rsi": rsi, "vwap": vwap, "macd": macd, "sig": ema(macd, 9),
                         "volx": v / v.rolling(20).mean(), "dayvol": v.groupby(day).cumsum()})


def table(name, i, side, lv, df, x, when):
    c, row, prev = df["Close"], x.iloc[i], x.iloc[i - 1]
    above = c.iloc[i] > row.vwap
    if above != (c.iloc[i - 1] > prev.vwap):
        vw = "BUY cross" if above else "SELL cross"
    else:
        vw = "ऊपर (BUY)" if above else "नीचे (SELL)"
    bull = row.macd > row.sig
    if bull != (prev.macd > prev.sig):
        mc = "BUY cross हुआ" if bull else "SELL cross हुआ"
    else:
        mc = "नया cross नहीं (" + ("BUY" if bull else "SELL") + " side)"
    spike = " 🔥" if row.volx > 2 else ""
    rows = [("Measure", "Price"), ("Entry", f"{lv[0]:.2f}"), ("Stop Loss", f"{lv[1]:.2f}"),
            ("Target 1", f"{lv[2]:.2f}"), ("Target 2", f"{lv[3]:.2f}"), ("Target 3", f"{lv[4]:.2f}"),
            ("Volume", f"{df['Volume'].iloc[i]:,.0f}"), ("Vol x avg", f"{row.volx:.1f}x{spike}"),
            ("Day Volume", f"{row.dayvol:,.0f}"), ("RSI", f"{row.rsi:.1f}"),
            ("VWAP", f"{row.vwap:.2f}"), ("VWAP signal", vw), ("MACD", mc)]
    body = "\n".join(f"{a:<11}| {b}" for a, b in rows)
    head = "🟢 BUY" if side == 1 else "🔴 SELL"
    return f"{head} <b>{html.escape(name)}</b> (5m, {when:%H:%M})\n<pre>{body}</pre>"


def send(text):
    for _ in range(5):
        r = requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                          data={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"}, timeout=30)
        if r.ok:
            time.sleep(1.1)
            return
        if r.status_code != 429:
            break
        time.sleep(r.json().get("parameters", {}).get("retry_after", 5) + 1)
    print("Telegram error:", r.status_code, r.text, flush=True)


def download(names, period="10d"):
    out = {}
    for i in range(0, len(names), 100):
        part = [s + ".NS" for s in names[i:i + 100]]
        try:
            data = yf.download(part, interval="5m", period=period, group_by="ticker",
                               auto_adjust=False, threads=True, progress=False)
        except Exception as e:
            print("download error:", e, flush=True)
            continue
        for s in part:
            try:
                d = data[s][["High", "Low", "Close", "Volume"]].dropna()
            except KeyError:
                continue
            if len(d):
                d.index = d.index.tz_convert(IST)
                out[s[:-3]] = d
    return out


def scan(names, sent, start, end):
    """एक हिस्सा download करके नए events के अलर्ट भेजता है।"""
    data = download(names)
    now = datetime.now(IST)
    count = 0
    for name, d in data.items():
        close_time = d.index + timedelta(minutes=MINUTES)
        done = close_time <= now  # सिर्फ़ बंद candles
        d, close_time = d[done], close_time[done]
        if len(d) < 50:
            continue
        x = None
        for i, kind, side, lv in events(d):
            t = close_time[i]
            if not (start < t <= end) or now - t > timedelta(minutes=20) or (name, t, kind) in sent:
                continue
            sent.add((name, t, kind))
            count += 1
            if kind in ("BUY", "SELL"):
                x = extras(d) if x is None else x
                send(table(name, i, side, lv, d, x, t))
            else:
                icon = "❌ Stop Loss" if kind == "SL" else f"✅ Target {kind[1]}"
                price = lv[1] if kind == "SL" else lv[int(kind[1]) + 1]
                trade = "BUY" if side == 1 else "SELL"
                send(f"{icon} hit: <b>{html.escape(name)}</b> @ {price:.2f} "
                     f"({trade} entry {lv[0]:.2f}, {t:%H:%M})")
    return len(data), count


def main():
    if not TOKEN or not CHAT_ID:
        raise SystemExit("Telegram secrets नहीं मिले")
    now = datetime.now(IST)

    def at(h, m):
        return now.replace(hour=h, minute=m, second=0, microsecond=0)

    if os.getenv("MANUAL") == "true":
        send(f"✅ 5 मिनट वाला नया bot जुड़ गया है। Stocks: {len(STOCKS)}")

    morning = now < at(11, 0)
    start, end = (at(9, 15), at(12, 30)) if morning else (at(12, 30), at(16, 0))
    if now.weekday() > 4 or now > end + timedelta(minutes=30):
        send("आज अब market का समय नहीं है।") if os.getenv("MANUAL") == "true" else None
        return

    # पहली candle बंद होने तक रुकें, फिर छुट्टी की जाँच
    while datetime.now(IST) < at(9, 21):
        time.sleep(20)
    check = download(["RELIANCE"], "1d").get("RELIANCE")
    if check is None or check.index[-1].date() != now.date():
        send("आज का data नहीं मिला (छुट्टी या Yahoo की दिक्कत)।")
        return

    found = download(STOCKS)
    missing = [s for s in STOCKS if s not in found]
    note = f"\nData नहीं मिला: {', '.join(missing)}" if missing else ""
    send(html.escape(f"📡 5m scan शुरू: {len(found)}/{len(STOCKS)} stocks का data मिला।{note}"))

    sent = set()
    while True:
        t = datetime.now(IST)
        if t > start:
            total = alerts = 0
            for i in range(0, len(STOCKS), 50):
                n, a = scan(STOCKS[i:i + 50], sent, start, end)
                total, alerts = total + n, alerts + a
            print(t.strftime("%H:%M"), "stocks:", total, "alerts:", alerts, flush=True)
        t = datetime.now(IST)
        if t > min(end, at(15, 30)) + timedelta(minutes=6):
            break
        # अगली 5 मिनट candle बंद होने के 30 second बाद
        nxt = t.replace(second=30, microsecond=0) + timedelta(minutes=5 - t.minute % 5)
        time.sleep((nxt - t).total_seconds())


if __name__ == "__main__":
    main()
