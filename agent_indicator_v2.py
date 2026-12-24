
# Agent Indicator - 5 Minute NSE Scanner -> Telegram
# Signal logic = Pine script, Settings = Agent Indicator photo
# केवल Observation के लिए, यह निवेश सलाह नहीं है

import gzip
import io
import json
import os
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests
import yfinance as yf

# ================= SETTINGS =================
INDICATOR_NAME = "AGENT INDICATOR"
# photo वाली settings (Source = Close)
SAMPLING_PERIOD = 100
RANGE_MULTIPLIER = 3.0
RR = [2, 3, 4] # Target 1, 2, 3
# आपकी Pine script वाली settings
OBS_MINUTES = 3
CUTOFF_MINUTES = 360 # 9:15 से 3:15 PM तक signal
MAX_DELAY_MINUTES = 60 # इससे पुराना signal नहीं भेजना
EMA_LEN = 20
VOL_MULT = 1.2
MAX_RANGE_ATR = 15.0
MIN_RANGE_ATR = 0.5
# True = signal तभी जब Range Filter (100/3) भी उसी दिशा में हो
# False = सिर्फ आपकी Pine script जैसा signal
USE_RANGE_FILTER = False
MIN_RATING = 0 # 0 = सब signal, 7 = सिर्फ 7/10 या ऊपर
CHUNK_SIZE = 80
STATE_FILE = "state.json"
# MCX (Upstox से data)
COMMODITIES = {"CRUDEOIL": "Crude Oil", "NATURALGAS": "Natural Gas", "GOLD": "Gold"}
MCX_CUTOFF_MINUTES = 840 # 9:00 से रात 11:00 बजे तक
# ============================================

IST = timezone(timedelta(hours=5, minutes=30))
BOT_TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_TOKEN")
             or os.getenv("BOT_TOKEN") or "").strip()
CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or os.getenv("CHAT_ID") or "").strip()
UPSTOX_TOKEN = (os.getenv("UPSTOX_ANALYTICS_TOKEN") or os.getenv("UPSTOX_ACCESS_TOKEN")
                or os.getenv("UPSTOX_TOKEN") or "").strip()

INDEX_LISTS = {
    "NIFTY50": "ind_nifty50list.csv",
    "NIFTY500": "ind_nifty500list.csv",
    "BANKNIFTY": "ind_niftybanklist.csv",
    "PSUBANK": "ind_niftypsubanklist.csv",
    "FMCG": "ind_niftyfmcglist.csv",
    "PHARMA": "ind_niftypharmalist.csv",
    "IT": "ind_niftyitlist.csv",
    "AUTO": "ind_niftyautolist.csv",
    "METAL": "ind_niftymetallist.csv",
    "ENERGY": "ind_niftyenergylist.csv",
    "REALTY": "ind_niftyrealtylist.csv",
    "MEDIA": "ind_niftymedialist.csv",
    "HEALTHCARE": "ind_niftyhealthcarelist.csv",
    "OILGAS": "ind_niftyoilgaslist.csv",
    "DURABLES": "ind_niftyconsumerdurableslist.csv",
    "FINANCE": "ind_niftyfinancelist.csv",
}
BASE_URLS = [
    "https://niftyindices.com/IndexConstituent/",
    "https://nsearchives.nseindia.com/content/indices/",
]
# लिस्ट download न हो तो backup
BACKUP = {
    "BANKNIFTY": "HDFCBANK ICICIBANK SBIN KOTAKBANK AXISBANK INDUSINDBK BANKBARODA PNB "
                 "FEDERALBNK IDFCFIRSTB AUBANK CANBK",
    "PSUBANK": "SBIN BANKBARODA PNB CANBK UNIONBANK INDIANB BANKINDIA IOB CENTRALBK "
               "UCOBANK MAHABANK PSB",
    "NIFTY50": "RELIANCE HDFCBANK ICICIBANK INFY TCS BHARTIARTL ITC LT SBIN AXISBANK "
               "KOTAKBANK HINDUNILVR BAJFINANCE MARUTI SUNPHARMA M&M HCLTECH NTPC TITAN "
               "ULTRACEMCO POWERGRID TATASTEEL ASIANPAINT ONGC ADANIENT ADANIPORTS "
               "COALINDIA WIPRO JSWSTEEL NESTLEIND",
}


def now_ist():
    return datetime.now(IST)


# ---------------- Telegram ----------------
def send(text, symbol=None, reply_to=None):
    """Message भेजता है और message_id लौटाता है (fail होने पर None)."""
    data = {"chat_id": CHAT_ID, "text": text, "disable_web_page_preview": True}
    if symbol:
        url = "https://www.tradingview.com/chart/?symbol=" + requests.utils.quote(symbol, safe="") + "&interval=5"
        data["reply_markup"] = {"inline_keyboard": [[{"text": "📈 TradingView Chart खोलें", "url": url}]]}
    if reply_to:
        # reply पर tap करने से आप सीधे पुराने signal message पर पहुँचेंगे
        data["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
    for _ in range(3):
        try:
            r = requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage", json=data, timeout=20)
            body = r.json()
            if body.get("ok"):
                time.sleep(1.1)
                return body["result"]["message_id"]
            if r.status_code == 429:
                time.sleep(body.get("parameters", {}).get("retry_after", 5) + 1)
                continue
            print("Telegram error:", body.get("description"))
            return None
        except (requests.RequestException, ValueError) as e:
            print("Telegram network error:", type(e).__name__)
            time.sleep(3)
    return None


# ---------------- Stock lists ----------------
def fetch_list(filename):
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "text/csv,*/*"}
    for base in BASE_URLS:
        try:
            r = requests.get(base + filename, headers=headers, timeout=20)
            r.raise_for_status()
            df = pd.read_csv(io.StringIO(r.text))
            syms = [s for s in df["Symbol"].astype(str).str.strip() if not s.startswith("DUMMY")]
            if syms:
                return syms
        except Exception as e:
            print(f"List fail {base}{filename}: {type(e).__name__}")
    return []


def load_universe():
    tags, missing = {}, []
    for name, filename in INDEX_LISTS.items():
        syms = fetch_list(filename)
        if not syms:
            missing.append(name)
            syms = BACKUP.get(name, "").split()
        for s in syms:
            tags.setdefault(s, []).append(name)
    return tags, missing


# ---------------- Price data ----------------
def clean(df):
    """सिर्फ पूरी (closed) 5 minute candle, IST time में."""
    df = df.dropna(subset=["Open", "High", "Low", "Close"])
    if df.empty:
        return df
    idx = df.index
    idx = idx.tz_localize("UTC") if idx.tz is None else idx
    df = df.set_axis(idx.tz_convert(IST))
    return df[df.index + pd.Timedelta(minutes=5) <= pd.Timestamp(now_ist())]


def download(tickers):
    out = {}
    for i in range(0, len(tickers), CHUNK_SIZE):
        chunk = tickers[i:i + CHUNK_SIZE]
        try:
            raw = yf.download(chunk, period="30d", interval="5m", group_by="ticker",
                              auto_adjust=False, progress=False, threads=True)
        except Exception as e:
            print("Download error:", e)
            continue
        for t in chunk:
            try:
                df = raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw
                df = clean(df)
                if len(df) > SAMPLING_PERIOD * 3:
                    out[t] = df
            except KeyError:
                pass
        time.sleep(1)
    return out


# ---------------- MCX data (Upstox) ----------------
def mcx_contracts():
    """हर commodity का सबसे पास वाला future contract: {symbol: instrument_key}."""
    url = "https://assets.upstox.com/market-quote/instruments/exchange/MCX.json.gz"
    try:
        r = requests.get(url, timeout=30)
        r.raise_for_status()
        rows = json.loads(gzip.decompress(r.content))
    except Exception as e:
        print("MCX list fail:", type(e).__name__)
        return {}
    today_ms = now_ist().replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000
    out = {}
    for sym in COMMODITIES:
        futs = [x for x in rows if x.get("instrument_type") == "FUT"
                and x.get("underlying_symbol") == sym and x.get("expiry", 0) >= today_ms]
        if futs:
            out[sym] = min(futs, key=lambda x: x["expiry"])["instrument_key"]
    return out


def mcx_candles(key):
    base = "https://api.upstox.com/v3/historical-candle/"
    k = requests.utils.quote(key, safe="")
    today = now_ist().date()
    urls = [f"{base}{k}/minutes/5/{today - timedelta(days=1)}/{today - timedelta(days=20)}",
            f"{base}intraday/{k}/minutes/5"]
    headers = {"Accept": "application/json", "Authorization": f"Bearer {UPSTOX_TOKEN}"}
    rows = []
    for url in urls:
        r = requests.get(url, headers=headers, timeout=20)
        if not r.ok:
            print("Upstox error:", r.status_code, r.text[:200])
            return None
        rows += r.json()["data"]["candles"]
    if not rows:
        return None
    df = pd.DataFrame([c[:6] for c in rows], columns=["Time", "Open", "High", "Low", "Close", "Volume"])
    df.index = pd.DatetimeIndex(pd.to_datetime(df.pop("Time"), utc=True))
    df = df[~df.index.duplicated(keep="last")].sort_index()
    return clean(df.astype(float))


def mcx_download(contracts):
    out = {}
    for sym, key in contracts.items():
        try:
            df = mcx_candles(key)
            if df is not None and len(df) > SAMPLING_PERIOD * 3:
                out["MCX:" + sym] = df
        except Exception as e:
            print("MCX data fail", sym, type(e).__name__)
    return out


# ---------------- Indicator ----------------
def range_filter_dir(src):
    """हर candle की दिशा: 1 = ऊपर, -1 = नीचे, 0 = कोई नहीं."""
    t = SAMPLING_PERIOD
    avg_range = src.diff().abs().ewm(span=t, adjust=False).mean()
    smooth = (avg_range.ewm(span=t * 2 - 1, adjust=False).mean() * RANGE_MULTIPLIER).fillna(0)
    x, r = src.to_numpy(float), smooth.to_numpy(float)
    prev, up, down = x[0], 0, 0
    out = [0]
    for i in range(1, len(x)):
        cur = max(prev, x[i] - r[i]) if x[i] > prev else min(prev, x[i] + r[i])
        if cur > prev:
            up, down = up + 1, 0
        elif cur < prev:
            up, down = 0, down + 1
        prev = cur
        out.append(1 if x[i] > cur and up > 0 else -1 if x[i] < cur and down > 0 else 0)
    return pd.Series(out, index=src.index)


def rma(series, n):
    return series.ewm(alpha=1 / n, adjust=False).mean()


def rsi(close, n=14):
    diff = close.diff()
    gain = rma(diff.clip(lower=0), n)
    loss = rma(-diff.clip(upper=0), n)
    return 100 - 100 / (1 + gain / loss)


def today_signals(df, open_time="09:15", cutoff=None):
    """आज के सभी signal. हर नए breakout पर एक signal."""
    day = now_ist().date()
    mask = df.index.date == day
    if mask.sum() < 2:
        return []
    today = df[mask]
    first = today.index[0]
    if first.strftime("%H:%M") != open_time:
        return []

    prev_close = df["Close"].shift()
    tr = pd.concat([df["High"] - df["Low"], (df["High"] - prev_close).abs(),
                    (df["Low"] - prev_close).abs()], axis=1).max(axis=1)
    atr = rma(tr, 14)
    ema = df["Close"].ewm(span=EMA_LEN, adjust=False).mean()
    vol_avg = df["Volume"].rolling(20).mean()
    rsi_all = rsi(df["Close"])
    direction = range_filter_dir(df["Close"])
    typical = (today["High"] + today["Low"] + today["Close"]) / 3
    vwap = (typical * today["Volume"]).cumsum() / today["Volume"].cumsum()

    opening = today[today.index < first + pd.Timedelta(minutes=OBS_MINUTES)]
    or_high, or_low = float(opening["High"].max()), float(opening["Low"].min())
    rng = or_high - or_low

    signals = []
    armed = {1: True, -1: True} # range में वापस आने पर ही अगला signal
    for ts, c in today.iloc[len(opening):].iterrows():
        if ts >= first + pd.Timedelta(minutes=cutoff or CUTOFF_MINUTES):
            break
        if c["Close"] <= or_high:
            armed[1] = True
        if c["Close"] >= or_low:
            armed[-1] = True
        if not (atr[ts] * MIN_RANGE_ATR <= rng <= atr[ts] * MAX_RANGE_ATR):
            continue
        if not (c["Volume"] > 0 and c["Volume"] >= vol_avg[ts] * VOL_MULT):
            continue
        close = c["Close"]
        buy = close > or_high and close > vwap[ts] and close > ema[ts] and close > c["Open"]
        sell = close < or_low and close < vwap[ts] and close < ema[ts] and close < c["Open"]
        if USE_RANGE_FILTER:
            buy, sell = buy and direction[ts] == 1, sell and direction[ts] == -1
        if not (buy or sell):
            continue
        side = 1 if buy else -1
        if not armed[side]:
            continue
        armed[side] = False
        obs, sl = (or_high, or_low) if buy else (or_low, or_high)
        signals.append({"ts": ts, "side": side, "close": float(close), "obs": obs, "sl": sl,
                "targets": [obs + side * rng * k for k in RR],
                "volume": float(c["Volume"]), "ratio": float(c["Volume"] / vol_avg[ts]),
                "rsi": float(rsi_all[ts]), "rf": int(direction[ts]),
                "open": float(c["Open"]), "high": float(c["High"]), "low": float(c["Low"])})
    return signals


# ---------------- Volume engine + Rating ----------------
def buy_share(sig):
    spread = sig["high"] - sig["low"]
    return (sig["close"] - sig["low"]) / spread if spread > 0 else 0.5


def rating(sig):
    """10 में से score."""
    side, ratio, value = sig["side"], sig["ratio"], sig["rsi"]
    share = buy_share(sig) if side == 1 else 1 - buy_share(sig)
    spread = sig["high"] - sig["low"]
    body = abs(sig["close"] - sig["open"]) / spread if spread > 0 else 0

    score = int(ratio >= 1.5) + int(ratio >= 2) + int(ratio >= 3) # volume: 3
    score += 2 if share >= 0.7 else 1 if share >= 0.5 else 0 # buying/selling: 2
    good_rsi = 55 <= value <= 75 if side == 1 else 25 <= value <= 45
    score += 2 if good_rsi else 1 if (value - 50) * side > 0 else 0 # RSI: 2
    score += 2 if sig["rf"] == side else 0 # Range Filter: 2
    score += int(body >= 0.6) # candle: 1
    return score


def signal_text(name, tags, sig, score):
    side = sig["side"]
    head = "🟢 BUY OBSERVATION" if side == 1 else "🔴 SELL OBSERVATION"
    label = "💪 STRONG" if score >= 8 else "👍 GOOD" if score >= 6 else "⚠️ WEAK"
    ratio = sig["ratio"]
    vol_label = "बहुत STRONG" if ratio >= 3 else "STRONG" if ratio >= 2 else "ठीक"
    buy_q = sig["volume"] * buy_share(sig)
    sell_q = sig["volume"] - buy_q
    t = sig["targets"]
    lines = [
        f"🔔 {INDICATOR_NAME}",
        head,
        f"📌 {name} [{', '.join(tags)}]",
        f"🕒 {sig['ts'] + pd.Timedelta(minutes=5):%d-%m-%Y %H:%M} | 5 मिनट",
        f"⭐ Rating: {score}/10 {label}",
        "",
        f"Observation @ {sig['obs']:.2f}",
        f"Ref SL @ {sig['sl']:.2f}",
        f"Ref Target 1 (1:{RR[0]}) @ {t[0]:.2f}",
        f"Ref Target 2 (1:{RR[1]}) @ {t[1]:.2f}",
        f"Ref Target 3 (1:{RR[2]}) @ {t[2]:.2f}",
        f"Signal candle का भाव: {sig['close']:.2f}",
        "",
        "📊 VOLUME (अनुमान)",
        f"Volume: {sig['volume']:,.0f} | {ratio:.1f}x average ({vol_label})",
        f"Buying: {buy_q:,.0f} ({buy_share(sig):.0%})",
        f"Selling: {sell_q:,.0f} ({1 - buy_share(sig):.0%})",
        f"RSI (14): {sig['rsi']:.1f}",
    ]
    if (sig["close"] - t[0]) * side >= 0:
        lines.append("⚠️ Price पहले ही Target 1 के पार है, पीछे मत भागिए")
    lines += ["", "सिर्फ observation, सलाह नहीं"]
    return "\n".join(lines)


# ---------------- Trade tracking ----------------
def track(trade, df):
    """Signal के बाद की candles में SL / Target hit देखता है."""
    last = pd.Timestamp(trade["last"])
    for ts, c in df[df.index > last].iterrows():
        if trade["done"] or ts.date() != last.date():
            break
        side = trade["side"]
        high, low = float(c["High"]), float(c["Low"])
        when = f"{ts + pd.Timedelta(minutes=5):%H:%M}"
        trade["last"] = ts.isoformat()
        kind = "BUY" if side == 1 else "SELL"
        # एक ही candle में दोनों लगें तो पहले SL माना जाता है
        if (low <= trade["sl"]) if side == 1 else (high >= trade["sl"]):
            trade["done"] = True
            trade["queue"].append(f"🔔 {INDICATOR_NAME}\n🛑 STOP LOSS HIT\n{trade['name']} ({kind})\nSL: {trade['sl']:.2f} | {when}")
            break
        while trade["hit"] < 3:
            target = trade["targets"][trade["hit"]]
            if not ((high >= target) if side == 1 else (low <= target)):
                break
            trade["hit"] += 1
            trade["queue"].append(f"🔔 {INDICATOR_NAME}\n✅ TARGET {trade['hit']} HIT\n{trade['name']} ({kind})\nTarget: {target:.2f} | {when}")
        if trade["hit"] == 3:
            trade["done"] = True


def flush(trade):
    while trade["queue"]:
        if send(trade["queue"][0], trade["tv"], trade["msg_id"]) is None:
            break
        trade["queue"].pop(0)


# ---------------- State ----------------
def load_state():
    today = now_ist().date().isoformat()
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            state = json.load(f)
        if state.get("date") == today:
            return state
    except (OSError, ValueError):
        pass
    return {"date": today, "sent": [], "trades": [], "started": False}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f)


# ---------------- Scan ----------------
def scan(universe, state, contracts):
    items = {} # yahoo ticker -> (name, tradingview symbol, tags)
    for sym, tags in universe.items():
        items[sym + ".NS"] = (sym, "NSE:" + sym.replace("&", "_").replace("-", "_"), tags)

    t = now_ist()
    # शेयर सिर्फ market के समय, MCX पूरे दिन
    stocks_open = (9, 20) <= (t.hour, t.minute) <= (15, 45)
    data = download(list(items)) if stocks_open else {}
    if not stocks_open:
        items = {}
    for sym in contracts:
        items["MCX:" + sym] = (COMMODITIES[sym], f"MCX:{sym}1!", ["MCX"])
    data.update(mcx_download(contracts))
    print(f"{now_ist():%H:%M} data मिला: {len(data)}/{len(items)}")

    for trade in state["trades"]:
        if trade["ticker"] in data:
            track(trade, data[trade["ticker"]])
        flush(trade)

    found = []
    done = set(state["sent"])
    fresh_after = pd.Timestamp(now_ist()) - pd.Timedelta(minutes=MAX_DELAY_MINUTES)
    for ticker, df in data.items():
        try:
            if ticker.startswith("MCX:"):
                sigs = today_signals(df, open_time="09:00", cutoff=MCX_CUTOFF_MINUTES)
            else:
                sigs = today_signals(df)
            for sig in sigs:
                key = f"{ticker}|{sig['ts'].isoformat()}" # एक signal दो बार नहीं
                if key in done or sig["ts"] + pd.Timedelta(minutes=5) < fresh_after:
                    continue
                score = rating(sig)
                if score >= MIN_RATING:
                    found.append((score, ticker, sig))
        except Exception:
            print("Error in", ticker)
            traceback.print_exc()

    for score, ticker, sig in sorted(found, key=lambda x: x[0], reverse=True):
        name, tv, tags = items[ticker]
        msg_id = send(signal_text(name, tags, sig, score), tv)
        if msg_id is None:
            continue
        state["sent"].append(f"{ticker}|{sig['ts'].isoformat()}")
        trade = {"ticker": ticker, "name": name, "tv": tv, "side": sig["side"], "sl": sig["sl"],
                 "targets": sig["targets"], "hit": 0, "done": False, "queue": [],
                 "msg_id": msg_id, "last": sig["ts"].isoformat()}
        track(trade, data[ticker])
        flush(trade)
        state["trades"].append(trade)
        save_state(state)

    save_state(state)
    return len(data)


# ---------------- Main ----------------
def main():
    if not BOT_TOKEN or not CHAT_ID:
        sys.exit("ERROR: GitHub Secrets में TELEGRAM_BOT_TOKEN और TELEGRAM_CHAT_ID डालें")

    if os.getenv("TEST_MODE") == "true":
        if send(f"🔔 {INDICATOR_NAME}\n✅ Bot जुड़ गया है", "NSE:NIFTY") is None:
            sys.exit("ERROR: Telegram message नहीं गया। Token / Chat ID जाँचें")
        universe, missing = load_universe()
        got = download([s + ".NS" for s in list(universe)[:10]])
        mcx = mcx_download(mcx_contracts()) if UPSTOX_TOKEN else {}
        send(f"Test: stocks={len(universe)}, data={len(got)}/10, MCX={len(mcx)}/{len(COMMODITIES)}, "
             f"list fail={missing or 'कोई नहीं'}")
        return

    now = now_ist()
    # RUN_UNTIL: इस run का आखिरी समय
    hh, mm = map(int, (os.getenv("RUN_UNTIL") or "23:05").split(":"))
    stop = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
   
