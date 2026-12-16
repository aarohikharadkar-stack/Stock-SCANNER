"""
KN - Smart TP SL Signals  ->  Telegram Bot  (5-minute)
-------------------------------------------------------
Logic = aapki Pine script ka same:
  EMA 5 / EMA 13 crossover, ATR(14) x 1.5 = Stop Loss, TP1/2/3 = 1R / 2R / 3R
  Signal sirf CONFIRMED (closed) 5-min candle par.

Extra: 10-point Score (RSI, Volume, VWAP, MACD, ADX, EMA50 ...)
Data : Dhan API (Indian price, MCX bhi)  --  na ho to indices ke liye Yahoo (free)

Install :  pip install requests pandas numpy yfinance
Env vars:  TG_TOKEN, TG_CHAT_ID           (zaroori)
           DHAN_CLIENT_ID, DHAN_TOKEN     (MCX ke liye zaroori, indices ke liye better)
Run     :  python kn_telegram_bot.py
Commands:  /scan  /status  /check  /help
"""
import os, io, json, time, html, datetime as dt
import numpy as np
import pandas as pd
import requests

# ============ SETTINGS (Pine inputs jaise) ============
FAST, SLOW, ATR_LEN = 5, 13, 14
SL_MULT = 1.5
RR1, RR2, RR3 = 1.0, 2.0, 3.0
TF_MIN = 5
POLL_SECONDS = 60

TG_TOKEN = os.environ.get("TG_TOKEN", "")
TG_CHAT = os.environ.get("TG_CHAT_ID", "")
DHAN_ID = os.environ.get("DHAN_CLIENT_ID", "")
DHAN_TOKEN = os.environ.get("DHAN_TOKEN", "")

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

# name -> (Yahoo ticker fallback, [Dhan index symbol candidates])
INDICES = {
    "NIFTY 50":       ("^NSEI",        ["NIFTY", "NIFTY 50"]),
    "SENSEX":         ("^BSESN",       ["SENSEX"]),
    "BANK NIFTY":     ("^NSEBANK",     ["BANKNIFTY", "NIFTY BANK"]),
    "FIN SERVICE":    ("^CNXFIN",      ["FINNIFTY", "NIFTY FIN SERVICE"]),
    "MIDCAP SELECT":  ("NIFTY_MID_SELECT.NS", ["MIDCPNIFTY", "NIFTY MID SELECT"]),
    "PRIVATE BANK":   ("NIFTY_PVT_BANK.NS",   ["NIFTY PVT BANK", "NIFTY PRIVATE BANK"]),
    "PSU BANK":       ("^CNXPSUBANK",  ["NIFTY PSU BANK"]),
    "IT":             ("^CNXIT",       ["NIFTY IT"]),
    "FMCG":           ("^CNXFMCG",     ["NIFTY FMCG"]),
    "ENERGY":         ("^CNXENERGY",   ["NIFTY ENERGY"]),
    "METAL":          ("^CNXMETAL",    ["NIFTY METAL"]),
    "REALTY":         ("^CNXREALTY",   ["NIFTY REALTY"]),
    "PHARMA":         ("^CNXPHARMA",   ["NIFTY PHARMA"]),
    "AUTO":           ("^CNXAUTO",     ["NIFTY AUTO"]),
    "CEMENT":         (None,           ["NIFTY CEMENT", "NIFTY INDIA CEMENT"]),
}
# MCX (Indian price) -- sirf Dhan se. Nearest expiry future auto-select hota hai.
MCX = {"GOLD": "GOLD", "CRUDE OIL": "CRUDEOIL", "NATURAL GAS": "NATURALGAS"}

STATE_FILE = "kn_state.json"
state = json.load(open(STATE_FILE)) if os.path.exists(STATE_FILE) else {}
snapshot = {}      # latest summary for /scan


# ============ TELEGRAM ============
def tg(method, **data):
    try:
        r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/{method}", data=data, timeout=20)
        return r.json()
    except Exception as e:
        print("telegram error", e)
        return {}

def send(text):
    tg("sendMessage", chat_id=TG_CHAT, text=text, parse_mode="HTML", disable_web_page_preview=True)


# ============ INDICATORS ============
def ema(s, n): return s.ewm(span=n, adjust=False).mean()
def rma(s, n): return s.ewm(alpha=1 / n, adjust=False).mean()

def rsi(c, n=14):
    d = c.diff()
    up, dn = rma(d.clip(lower=0), n), rma(-d.clip(upper=0), n)
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))

def atr(df, n=14):
    pc = df["close"].shift()
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
    return rma(tr, n)

def adx(df, n=14):
    up, dn = df["high"].diff(), -df["low"].diff()
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    mdm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    a = atr(df, n)
    pdi, mdi = 100 * rma(pdm, n) / a, 100 * rma(mdm, n) / a
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    return rma(dx.fillna(0), n)

def vwap(df):
    if df["volume"].sum() == 0:
        return pd.Series(np.nan, index=df.index)
    tp = (df["high"] + df["low"] + df["close"]) / 3
    day = df.index.date
    return (tp * df["volume"]).groupby(day).cumsum() / df["volume"].groupby(day).cumsum()


# ============ DATA ============
_scrip = None
def scrip_master():
    global _scrip
    if _scrip is None:
        r = requests.get("https://images.dhan.co/api-data/api-scrip-master.csv", timeout=60)
        _scrip = pd.read_csv(io.StringIO(r.text), low_memory=False)
    return _scrip

def _norm(s): return str(s).upper().replace(" ", "").replace("-", "").replace("_", "")

def dhan_lookup(kind, key):
    """returns (securityId, exchangeSegment, instrument)"""
    m = scrip_master()
    if kind == "index":
        x = m[(m["SEM_SEGMENT"] == "I")]
        names = [_norm(k) for k in key]
        x = x[x["SEM_TRADING_SYMBOL"].map(_norm).isin(names) | x["SEM_CUSTOM_SYMBOL"].map(_norm).isin(names)]
        if x.empty: raise ValueError("index id nahi mila")
        return str(int(x.iloc[0]["SEM_SMST_SECURITY_ID"])), "IDX_I", "INDEX"
    x = m[(m["SEM_EXM_EXCH_ID"] == "MCX") & (m["SEM_INSTRUMENT_NAME"] == "FUTCOM")]
    x = x[x["SEM_TRADING_SYMBOL"].astype(str).str.upper().str.startswith(key + "-")].copy()
    x["exp"] = pd.to_datetime(x["SEM_EXPIRY_DATE"], errors="coerce")
    x = x[x["exp"].dt.date >= dt.date.today()].sort_values("exp")
    if x.empty: raise ValueError("MCX contract nahi mila")
    return str(int(x.iloc[0]["SEM_SMST_SECURITY_ID"])), "MCX_COMM", "FUTCOM"

def dhan_candles(sec, seg, inst):
    now = dt.datetime.now(IST)
    body = {"securityId": sec, "exchangeSegment": seg, "instrument": inst, "interval": str(TF_MIN),
            "fromDate": (now - dt.timedelta(days=6)).strftime("%Y-%m-%d 09:00:00"),
            "toDate": now.strftime("%Y-%m-%d %H:%M:%S")}
    h = {"access-token": DHAN_TOKEN, "client-id": DHAN_ID, "Content-Type": "application/json"}
    r = requests.post("https://api.dhan.co/v2/charts/intraday", json=body, headers=h, timeout=30).json()
    if "close" not in r: raise ValueError(str(r)[:120])
    df = pd.DataFrame({k: r[k] for k in ["open", "high", "low", "close", "volume"]})
    df.index = pd.to_datetime(r["timestamp"], unit="s", utc=True).tz_convert(IST)
    return df

def yahoo_candles(ticker):
    import yfinance as yf
    df = yf.Ticker(ticker).history(period="5d", interval=f"{TF_MIN}m")
    df = df.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]]
    df.index = df.index.tz_convert(IST)
    return df

def get_df(name):
    if name in MCX:
        if not DHAN_TOKEN: raise ValueError("MCX ke liye Dhan token chahiye")
        df = dhan_candles(*dhan_lookup("mcx", MCX[name]))
    else:
        yh, cands = INDICES[name]
        if DHAN_TOKEN:
            try: df = dhan_candles(*dhan_lookup("index", cands))
            except Exception: df = yahoo_candles(yh) if yh else (_ for _ in ()).throw(ValueError("data nahi mila"))
        elif yh:
            df = yahoo_candles(yh)
        else:
            raise ValueError("data source nahi (Dhan token do)")
    df = df.dropna(subset=["close"])
    now = pd.Timestamp.now(tz=IST)
    while len(df) and df.index[-1] + pd.Timedelta(minutes=TF_MIN) > now:   # adhuri candle hatao
        df = df.iloc[:-1]
    if len(df) < 60: raise ValueError("kam candles")
    return df


# ============ SCORE (10 me se kitne match) ============
def score(df, d):
    c, e13 = df["close"], ema(df["close"], SLOW)
    r = rsi(c); a = atr(df)
    macd = ema(c, 12) - ema(c, 26); hist = macd - ema(macd, 9)
    vw = vwap(df); vol_avg = df["volume"].rolling(20).mean()
    L = df.iloc[-1]
    body_ok = abs(L.close - L.open) >= 0.5 * max(L.high - L.low, 1e-9) and (L.close > L.open) == (d == 1)
    rs = r.iloc[-1]
    checks = [
        ("Price EMA50 ke sahi side",      (c.iloc[-1] > ema(c, 50).iloc[-1]) == (d == 1)),
        ("EMA13 slope sahi direction",    (e13.iloc[-1] - e13.iloc[-4]) * d > 0),
        ("RSI sahi zone (50-72 / 28-50)", (50 <= rs <= 72) if d == 1 else (28 <= rs <= 50)),
        ("RSI direction sahi",            (r.iloc[-1] - r.iloc[-4]) * d > 0),
        ("Volume > 1.2x avg(20)",         None if df["volume"].sum() == 0 else L.volume > 1.2 * vol_avg.iloc[-1]),
        ("Price VWAP ke sahi side",       None if np.isnan(vw.iloc[-1]) else (L.close > vw.iloc[-1]) == (d == 1)),
        ("MACD histogram sahi side",      (hist.iloc[-1] > 0) == (d == 1)),
        ("ADX > 20 (trend hai)",          adx(df).iloc[-1] > 20),
        ("Strong candle body",            bool(body_ok)),
        ("Price EMA13 se zyada door nahi", abs(L.close - e13.iloc[-1]) < 1.5 * a.iloc[-1]),
    ]
    valid = [x for x in checks if x[1] is not None]
    passed = sum(1 for x in valid if x[1])
    pts = round(passed / len(valid) * 10) if valid else 0
    return pts, checks, rs, L.volume, (vol_avg.iloc[-1] if not np.isnan(vol_avg.iloc[-1]) else 0)

def verdict(pts):
    if pts >= 8: return "✅ STRONG - trade le sakte hain"
    if pts >= 6: return "⚠️ MEDIUM - sirf careful entry, chhota size"
    return "❌ WEAK - avoid karein"

def fmt(x): return f"{x:,.2f}"


# ============ MAIN LOGIC ============
def process(name):
    df = get_df(name)
    ef, es, at = ema(df["close"], FAST), ema(df["close"], SLOW), atr(df, ATR_LEN)
    ts = str(df.index[-1])
    L = df.iloc[-1]
    day_open = df[df.index.date == df.index[-1].date()]["open"].iloc[0]
    snapshot[name] = dict(price=L.close, chg=(L.close / day_open - 1) * 100, rsi=rsi(df["close"]).iloc[-1],
                          trend=1 if ef.iloc[-1] > es.iloc[-1] else -1, ts=ts)
    st = state.setdefault(name, {})
    if st.get("ts") == ts: return          # ye candle pehle hi process ho chuki
    st["ts"] = ts

    # --- chalte hue trade ka update (SL / TP hit) ---
    if st.get("dir") and not st.get("closed"):
        d = st["dir"]
        if (L.low <= st["sl"]) if d == 1 else (L.high >= st["sl"]):
            st["closed"] = True
            send(f"❌ <b>{html.escape(name)}</b> - STOP LOSS hit @ {fmt(st['sl'])}")
        else:
            for i, k in enumerate(["tp1", "tp2", "tp3"], 1):
                if not st.get(f"h{i}") and ((L.high >= st[k]) if d == 1 else (L.low <= st[k])):
                    st[f"h{i}"] = True
                    send(f"🎯 <b>{html.escape(name)}</b> - TARGET {i} hit ✓ @ {fmt(st[k])}")
            if st.get("h3"): st["closed"] = True

    # --- naya signal (sirf closed candle par crossover) ---
    up = ef.iloc[-2] <= es.iloc[-2] and ef.iloc[-1] > es.iloc[-1]
    dn = ef.iloc[-2] >= es.iloc[-2] and ef.iloc[-1] < es.iloc[-1]
    if up or dn:
        d = 1 if up else -1
        entry = L.close
        risk = at.iloc[-1] * SL_MULT
        sl = entry - d * risk
        tps = [entry + d * risk * x for x in (RR1, RR2, RR3)]
        pts, checks, rs, v, va = score(df, d)
        st.update(dir=d, entry=entry, sl=sl, tp1=tps[0], tp2=tps[1], tp3=tps[2],
                  h1=False, h2=False, h3=False, closed=False)
        icon, word = ("🟢", "BUY") if d == 1 else ("🔴", "SELL")
        vol_line = f"{v:,.0f} (avg {va:,.0f})" if v else "N/A (index)"
        rows = "\n".join(("✅ " if ok else "➖ " if ok is None else "❌ ") + t for t, ok in checks)
        box = (f"ENTRY : {fmt(entry)}\nSL    : {fmt(sl)}\n"
               f"TP1   : {fmt(tps[0])}  ({RR1:g}R)\nTP2   : {fmt(tps[1])}  ({RR2:g}R)\nTP3   : {fmt(tps[2])}  ({RR3:g}R)\n"
               f"──────────────\nRSI   : {rs:.1f}\nVOL   : {vol_line}\nSCORE : {pts}/10")
        send(f"{icon}{icon} <b>{word} SIGNAL</b> {icon}{icon}\n<b>{html.escape(name)}</b> | {TF_MIN}m | "
             f"{df.index[-1].strftime('%H:%M')}\n<pre>{box}</pre>\n<pre>{html.escape(rows)}</pre>\n<b>{verdict(pts)}</b>")


def in_session(name):
    n = dt.datetime.now(IST)
    if n.weekday() >= 5: return False
    t = n.hour * 60 + n.minute
    return (540 <= t <= 1425) if name in MCX else (555 <= t <= 935)   # MCX 9:00-23:45, NSE 9:15-15:35


def cmd_scan():
    if not snapshot: return send("Abhi data nahi aaya, 1 minute baad try karein.")
    rows = sorted(snapshot.items(), key=lambda kv: -abs(kv[1]["chg"]))
    lines = [f"{'🟢' if v['trend'] == 1 else '🔴'} {k:<14}{v['chg']:+6.2f}%  RSI {v['rsi']:.0f}" for k, v in rows]
    send("<b>Momentum Scan (day open se)</b>\n<pre>" + html.escape("\n".join(lines)) + "</pre>")

def cmd_status():
    live = [f"{'🟢' if s['dir'] == 1 else '🔴'} {k}  E {fmt(s['entry'])}  SL {fmt(s['sl'])}  "
            f"TP {'1' if s.get('h1') else '-'}{'2' if s.get('h2') else '-'}{'3' if s.get('h3') else '-'}"
            for k, s in state.items() if s.get("dir") and not s.get("closed")]
    send("<b>Open trades</b>\n<pre>" + html.escape("\n".join(live) or "Koi open signal nahi") + "</pre>")

def cmd_check():
    out = []
    for n in list(INDICES) + list(MCX):
        try: get_df(n); out.append(f"✅ {n}")
        except Exception as e: out.append(f"❌ {n}: {str(e)[:50]}")
    send("<pre>" + html.escape("\n".join(out)) + "</pre>")

HELP = ("<b>KN Signal Bot</b>\n/scan - momentum list\n/status - open trades\n/check - data check\n"
        "Signal 5-min candle close hote hi apne aap aayega.")

def handle_updates(offset):
    r = tg("getUpdates", offset=offset, timeout=0).get("result", [])
    for u in r:
        offset = u["update_id"] + 1
        m = (u.get("message") or {})
        if str(m.get("chat", {}).get("id")) != str(TG_CHAT): continue
        t = (m.get("text") or "").split()[0].lower() if m.get("text") else ""
        {"/scan": cmd_scan, "/status": cmd_status, "/check": cmd_check}.get(t, lambda: send(HELP))()
    return offset


def main():
    assert TG_TOKEN and TG_CHAT, "TG_TOKEN aur TG_CHAT_ID set karein"
    send("🤖 KN Signal Bot chalu ✅  (5-min)\n/help dekhein")
    offset, last = 0, 0
    start = time.time()
    while True:
        if time.time() - start > int(os.environ.get("MAX_RUN_MINUTES", "9999")) * 60:
            break
        offset = handle_updates(offset)
        if time.time() - last >= POLL_SECONDS:
            last = time.time()
            for n in list(INDICES) + list(MCX):
                if not in_session(n): continue
                try: process(n)
                except Exception as e: print(n, "error:", e)
            json.dump(state, open(STATE_FILE, "w"))
        time.sleep(3)

if __name__ == "__main__":
    main()
