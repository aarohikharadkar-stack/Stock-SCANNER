"""5-minute NSE scanner (price > 1000) with Telegram alerts."""
import io, os, time, datetime as dt
import numpy as np
import pandas as pd
import requests
import yfinance as yf

# ===== SETTINGS =====
MIN_PRICE = 1000        # only stocks above this price
MIN_TURNOVER_CR = 1     # average daily turnover in crore (0 = no filter)
MIN_CONFIRM = 2         # how many of RSI / MACD / VWAP must agree (1, 2 or 3)
EMA_FAST, EMA_SLOW = 5, 13
ATR_LEN, SL_MULT = 14, 1.5

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")
SESSION = os.environ.get("SESSION") or "auto"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
HEADERS = {"User-Agent": "Mozilla/5.0"}


def now():
    return dt.datetime.now(IST)


def at(h, m):
    return now().replace(hour=h, minute=m, second=0, microsecond=0)


# ===== TELEGRAM =====
def tg(method, **kw):
    for _ in range(3):
        try:
            r = requests.post(f"https://api.telegram.org/bot{TOKEN}/{method}", timeout=30, **kw)
            if r.ok:
                return True
            print("Telegram error:", r.text)
        except Exception as e:
            print("Telegram error:", type(e).__name__)
        time.sleep(5)
    return False


def send(blocks):
    msg = ""
    for b in blocks:
        if len(msg) + len(b) > 3800:
            tg("sendMessage", data={"chat_id": CHAT, "text": msg})
            time.sleep(1)
            msg = ""
        msg += b + "\n\n"
    if msg:
        tg("sendMessage", data={"chat_id": CHAT, "text": msg})


# ===== STOCK LIST =====
def nse_csv(url):
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    df = pd.read_csv(io.StringIO(r.text))
    df.columns = [str(c).strip() for c in df.columns]
    return df


def get_universe():
    try:
        df = nse_csv("https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv")
        symbols = df[df["SERIES"].astype(str).str.strip() == "EQ"]["SYMBOL"]
    except Exception as e:
        print("Full list failed, using stocks.csv:", e)
        symbols = pd.read_csv("stocks.csv").iloc[:, 0]
    symbols = [str(s).strip().replace(".NS", "") for s in symbols]

    fno, n50 = set(), set()
    try:
        df = nse_csv("https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv")
        fno = {str(s).strip() for s in df["SYMBOL"]}
    except Exception as e:
        print("F&O list failed:", e)
    try:
        df = nse_csv("https://nsearchives.nseindia.com/content/indices/ind_nifty50list.csv")
        n50 = {str(s).strip() for s in df["Symbol"]}
    except Exception as e:
        print("Nifty 50 list failed:", e)
    return symbols, fno, n50


# ===== DATA =====
def download(symbols, period, interval):
    out = {}
    for i in range(0, len(symbols), 100):
        batch = symbols[i:i + 100]
        try:
            data = yf.download([s + ".NS" for s in batch], period=period, interval=interval,
                               group_by="ticker", auto_adjust=False, progress=False, threads=True)
        except Exception as e:
            print("Download error:", e)
            continue
        for s in batch:
            try:
                d = data[s + ".NS"].dropna(subset=["Close"])
                if len(d):
                    out[s] = d
            except KeyError:
                pass
        time.sleep(1)
    return out


def filter_by_price(symbols):
    keep = []
    for s, d in download(symbols, "10d", "1d").items():
        turnover = (d["Close"] * d["Volume"]).mean() / 1e7
        if d["Close"].iloc[-1] > MIN_PRICE and turnover >= MIN_TURNOVER_CR:
            keep.append(s)
    return keep


# ===== INDICATORS =====
def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def rma(s, n):
    return s.ewm(alpha=1 / n, adjust=False).mean()


def cross_up(a, b):
    return (a > b) & (a.shift() <= b.shift())


def cross_down(a, b):
    return (a < b) & (a.shift() >= b.shift())


def indicators(df):
    d = df.copy()
    if d.index.tz is None:
        d.index = d.index.tz_localize("UTC")
    d.index = d.index.tz_convert(IST)
    c, h, l, v = d["Close"], d["High"], d["Low"], d["Volume"]

    d["fast"], d["slow"] = ema(c, EMA_FAST), ema(c, EMA_SLOW)
    diff = c.diff()
    up, down = rma(diff.clip(lower=0), 14), rma(-diff.clip(upper=0), 14)
    d["rsi"] = 100 * up / (up + down).replace(0, np.nan)
    d["macd"] = ema(c, 12) - ema(c, 26)
    d["macds"] = ema(d["macd"], 9)

    day = d.index.date
    tp = (h + l + c) / 3
    d["vwap"] = (tp * v).groupby(day).cumsum() / v.groupby(day).cumsum().replace(0, np.nan)

    pc = c.shift()
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    d["atr"] = rma(tr, ATR_LEN)

    # OD SOFTWARE logic: range filter + EMA 50 + EMA 8/55 cross
    smooth = ema(d["atr"] * 3.5, 27).to_numpy()
    close = c.to_numpy()
    filt = np.empty(len(close))
    prev = close[0]
    for i in range(len(close)):
        if i < 50:
            prev = close[i]
        elif close[i] > prev:
            prev = max(prev, close[i] - smooth[i])
        else:
            prev = min(prev, close[i] + smooth[i])
        filt[i] = prev
    f = pd.Series(filt, index=d.index)
    e50, e8, e55 = ema(c, 50), ema(c, 8), ema(c, 55)

    d["kn_buy"] = cross_up(d["fast"], d["slow"])
    d["kn_sell"] = cross_down(d["fast"], d["slow"])
    d["od_buy"] = (cross_up(c, f) & (c > e50)) | cross_up(e8, e55)
    d["od_sell"] = (cross_down(c, f) & (c < e50)) | cross_down(e8, e55)

    d["buy_score"] = ((d["rsi"] > 50).astype(int) + (d["macd"] > d["macds"]).astype(int)
                      + (c > d["vwap"]).astype(int))
    d["sell_score"] = ((d["rsi"] < 50).astype(int) + (d["macd"] < d["macds"]).astype(int)
                       + (c < d["vwap"]).astype(int))
    d["buy"] = (d["kn_buy"] | d["od_buy"]) & (d["buy_score"] >= MIN_CONFIRM)
    d["sell"] = (d["kn_sell"] | d["od_sell"]) & (d["sell_score"] >= MIN_CONFIRM)
    return d


def signals_between(symbol, df, start, end, tag):
    """Signals from completed candles whose close time is in (start, end]."""
    if len(df) < 60:
        return []
    d = indicators(df)
    closed = d.index + pd.Timedelta(minutes=5)
    d = d[(closed > start) & (closed <= end) & (d["buy"] | d["sell"])]
    found = []
    for t, r in d.iterrows():
        side = "BUY" if r["buy"] else "SELL"
        k = 1 if side == "BUY" else -1
        entry = float(r["Close"])
        risk = float(r["atr"]) * SL_MULT
        kn = r["kn_buy"] if side == "BUY" else r["kn_sell"]
        od = r["od_buy"] if side == "BUY" else r["od_sell"]
        found.append({
            "time": (t + pd.Timedelta(minutes=5)).strftime("%H:%M"), "symbol": symbol,
            "signal": side, "type": tag,
            "setup": "+".join(n for n, x in (("EMA", kn), ("OD", od)) if x),
            "price": round(entry, 2), "sl": round(entry - k * risk, 2),
            "tp1": round(entry + k * risk, 2), "tp2": round(entry + k * 2 * risk, 2),
            "tp3": round(entry + k * 3 * risk, 2), "rsi": round(float(r["rsi"]), 1),
            "macd": "Up" if r["macd"] > r["macds"] else "Down",
            "vwap": round(float(r["vwap"]), 2),
            "score": int(r["buy_score"] if side == "BUY" else r["sell_score"]),
        })
    return found


def text(s):
    icon = "🟢" if s["signal"] == "BUY" else "🔴"
    return (f"{icon} {s['signal']}  {s['symbol']}  [{s['type']}]\n"
            f"Time {s['time']} | Price {s['price']} | {s['setup']}\n"
            f"SL {s['sl']} | TP {s['tp1']} / {s['tp2']} / {s['tp3']}\n"
            f"RSI {s['rsi']} | MACD {s['macd']} | VWAP {s['vwap']} | Score {s['score']}/3")


# ===== MAIN =====
def main():
    if not TOKEN or not CHAT:
        raise SystemExit("Add TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in GitHub Secrets")
    if now().weekday() >= 5:
        send(["Market closed (weekend)."])
        return

    session = SESSION
    if session == "auto":
        session = "1" if now() < at(12, 30) else "2"
    start = at(9, 15) if session == "1" else at(12, 30)
    end = at(12, 30) if session == "1" else at(15, 30)

    symbols, fno, n50 = get_universe()
    symbols = filter_by_price(symbols)
    if not symbols:
        send(["⚠️ Stock list or price data not available. Check the GitHub log."])
        return
    tags = {s: "NIFTY50" if s in n50 else "FNO" if s in fno else "CASH" for s in symbols}
    send([f"✅ Scanner started (part {session}). Stocks above ₹{MIN_PRICE}: {len(symbols)}"])

    sent = set()
    last = start
    while True:
        first = start + dt.timedelta(minutes=5)
        if now() < first:
            time.sleep((first - now()).total_seconds() + 20)
        began = now()
        data = download(symbols, "5d", "5m")
        new = []
        for s, df in data.items():
            # look back 20 minutes before the last scan so late data is not missed
            lo = max(start, last - dt.timedelta(minutes=20))
            for sig in signals_between(s, df, lo, min(began, end), tags[s]):
                key = (s, sig["time"], sig["signal"])
                if key not in sent:
                    sent.add(key)
                    new.append(sig)
        last = began
        new.sort(key=lambda x: (x["time"], x["signal"], -x["score"]))
        if new:
            send([text(x) for x in new])
        print(now().strftime("%H:%M"), "scanned", len(data), "new", len(new))
        if began >= end + dt.timedelta(minutes=5):
            break
        time.sleep(max(0, 300 - (now() - began).total_seconds()))

    if session == "2":
        report(symbols, tags)


def report(symbols, tags):
    """Full day data as a CSV file."""
    rows = []
    for s, df in download(symbols, "5d", "5m").items():
        rows += signals_between(s, df, at(9, 15), at(15, 30), tags[s])
    if not rows:
        send(["📊 No signals today (or market holiday)."])
        return
    table = pd.DataFrame(rows).sort_values(["time", "symbol"])
    buys = int((table["signal"] == "BUY").sum())
    send([f"📊 Day summary\n🟢 BUY: {buys}\n🔴 SELL: {len(table) - buys}"])
    name = f"signals_{now():%Y-%m-%d}.csv"
    tg("sendDocument", data={"chat_id": CHAT},
       files={"document": (name, table.to_csv(index=False).encode("utf-8"))})


if __name__ == "__main__":
    main()
