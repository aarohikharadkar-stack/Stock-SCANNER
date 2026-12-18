"""
OBS Single Signal Scanner (NSE) - Python port of the TradingView Pine script.

Setup:
    pip install -r requirements.txt
    export TELEGRAM_BOT_TOKEN="123456:ABC..."   # from @BotFather
    export TELEGRAM_CHAT_ID="123456789"         # from @userinfobot
    python obs_scanner.py --test                # sends a test message
    python obs_scanner.py                       # runs 9:15 - 15:40 IST, Mon-Fri

Never commit your token to GitHub. Keep it in environment variables.
Educational tool, not investment advice.
"""
import os
import io
import sys
import json
import time
import html
import argparse
from datetime import datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests
import yfinance as yf

IST = ZoneInfo("Asia/Kolkata")

# ===================== SETTINGS (same as Pine inputs) =====================
OBS_MINS = 3          # Observation minutes (first candle range)
CUTOFF_MIN = 240      # No signal after N minutes from open
EMA_LEN = 20
VOL_MULT = 1.2        # Volume x avg
MAX_RNG_ATR = 15.0
MIN_RNG_ATR = 0.5
VOL_AVG_LEN = 20
ATR_LEN = 14
RSI_LEN = 14

ALERT_START = (9, 15)   # alerts only inside this window (IST)
ALERT_END = (15, 40)

# Leave empty to scan NIFTY 200 (downloaded from NSE). Or put your own list.
CUSTOM_SYMBOLS = []     # e.g. ["RELIANCE", "TCS", "PREMIERENE"]
INDEX_LIST_URL = "https://nsearchives.nseindia.com/content/indices/ind_nifty200list.csv"
FALLBACK_SYMBOLS = [
    "RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "INFY", "SBIN", "BHARTIARTL", "ITC",
    "LT", "AXISBANK", "KOTAKBANK", "HINDUNILVR", "BAJFINANCE", "MARUTI", "SUNPHARMA",
    "TATAMOTORS", "TATASTEEL", "NTPC", "POWERGRID", "ONGC", "ADANIENT", "ADANIPORTS",
    "WIPRO", "HCLTECH", "TITAN", "ULTRACEMCO", "M&M", "JSWSTEEL", "COALINDIA", "PREMIERENE",
]

# Link opened by the button under each alert. Replace with your broker/app link.
# Telegram only allows https links; on a phone they open the installed app.
TRADE_APP_URL = "https://www.tradingview.com/chart/?symbol=NSE%3A{symbol}&interval=3"

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
STATE_FILE = "state.json"

FOREIGN_WORDS = (
    "FPI", "FII", "FOREIGN", "MAURITIUS", "SINGAPORE", "MORGAN STANLEY", "GOLDMAN",
    "CITIGROUP", "NOMURA", "JPMORGAN", "BNP", "SOCIETE", "UBS", "GOVERNMENT OF",
    "ABU DHABI", "NORGES", "VANGUARD", "BLACKROCK", "LUXEMBOURG", "IRELAND", "CAYMAN",
)
INST_WORDS = (
    "FUND", "MUTUAL", "INSURANCE", "LIC ", "ASSET", "INVESTMENT", "PENSION", "TRUST",
)


# ============================= NSE helpers =============================
class NSE:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/120 Safari/537.36",
            "Accept": "application/json,text/plain,*/*",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": "https://www.nseindia.com/",
        })
        self.warm_t = 0

    def _warm(self):
        if time.time() - self.warm_t > 900:
            self.s.get("https://www.nseindia.com", timeout=15)
            self.warm_t = time.time()

    def get(self, url):
        self._warm()
        r = self.s.get(url, timeout=20)
        r.raise_for_status()
        return r

    def json(self, url):
        return self.get(url).json()


def load_universe(nse):
    if CUSTOM_SYMBOLS:
        return CUSTOM_SYMBOLS
    try:
        df = pd.read_csv(io.StringIO(nse.get(INDEX_LIST_URL).text))
        syms = df["Symbol"].astype(str).str.strip().tolist()
        if len(syms) > 20:
            return syms
    except Exception as e:
        print("Index list download failed, using fallback:", e)
    return FALLBACK_SYMBOLS


def num(x):
    try:
        return float(str(x).replace(",", ""))
    except Exception:
        return 0.0


class Context:
    """FII/DII totals, bulk/block deals and delivery % from NSE (best effort)."""

    def __init__(self, nse):
        self.nse = nse
        self.t = 0
        self.fii = []
        self.deals = {}
        self.deliv = {}

    def refresh(self):
        if time.time() - self.t < 3600:
            return
        self.t = time.time()
        try:
            self.fii = self.nse.json("https://www.nseindia.com/api/fiidiiTradeReact")
        except Exception as e:
            print("FII/DII fetch failed:", e)
        try:
            data = self.nse.json("https://www.nseindia.com/api/snapshot-capital-market-largedeal")
            deals = {}
            for key, kind in (("BULK_DEALS_DATA", "Bulk"), ("BLOCK_DEALS_DATA", "Block")):
                for d in data.get(key, []) or []:
                    deals.setdefault(str(d.get("symbol", "")).strip(), []).append({
                        "kind": kind,
                        "client": str(d.get("clientName", "")),
                        "side": str(d.get("buySell", "")).upper(),
                        "qty": int(num(d.get("qty", 0))),
                        "price": num(d.get("watp", 0)),
                    })
            self.deals = deals
        except Exception as e:
            print("Deals fetch failed:", e)
        if not self.deliv:
            self._load_delivery()

    def _load_delivery(self):
        today = datetime.now(IST).date()
        for i in range(1, 8):
            d = today - timedelta(days=i)
            if d.weekday() >= 5:
                continue
            url = f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{d:%d%m%Y}.csv"
            try:
                df = pd.read_csv(io.StringIO(self.nse.get(url).text))
                df.columns = df.columns.str.strip()
                df["SERIES"] = df["SERIES"].astype(str).str.strip()
                df = df[df["SERIES"] == "EQ"]
                self.deliv = {str(r["SYMBOL"]).strip(): num(r["DELIV_PER"]) for _, r in df.iterrows()}
                return
            except Exception:
                continue

    def fii_line(self):
        parts = []
        for row in self.fii or []:
            cat = str(row.get("category", "")).replace("*", "").strip()
            parts.append(f"{cat}: net ₹{num(row.get('netValue')):,.0f} Cr")
        return " | ".join(parts) if parts else "n/a"

    def institution(self, sym, vol_ratio):
        lines, flag = [], ""
        for d in self.deals.get(sym, [])[:3]:
            name = d["client"].upper()
            tag = "FII/foreign (name-based guess)" if any(w in name for w in FOREIGN_WORDS) \
                else ("Institution (name-based guess)" if any(w in name for w in INST_WORDS) else "Other")
            lines.append(f"{d['kind']} {d['side']} {d['qty']:,} @ ₹{d['price']:,.2f}\n"
                         f"   {html.escape(d['client'][:45])} [{tag}]")
            if d["side"].startswith("B") and tag.startswith(("FII", "Inst")) and vol_ratio >= VOL_MULT:
                flag = "🏦 <b>FII/Institution BUYING with high volume</b>\n"
        if not lines:
            lines = ["No bulk/block deal in latest NSE data"]
        return flag, "\n".join(lines)


# ============================= data + indicators =============================
def fetch(batch):
    raw = yf.download([s + ".NS" for s in batch], period="5d", interval="1m",
                      group_by="ticker", auto_adjust=False, progress=False, threads=True)
    out = {}
    for s in batch:
        try:
            df = raw[s + ".NS"] if isinstance(raw.columns, pd.MultiIndex) else raw
            df = df.dropna(subset=["Close"]).rename(columns=str.lower)[
                ["open", "high", "low", "close", "volume"]]
            if df.empty:
                continue
            df.index = df.index.tz_localize("UTC").tz_convert(IST) if df.index.tz is None \
                else df.index.tz_convert(IST)
            out[s] = df.between_time("09:15", "15:29")
        except Exception:
            continue
    return out


def to_3m(df1, now):
    bars = df1.resample("3min").agg({"open": "first", "high": "max", "low": "min",
                                     "close": "last", "volume": "sum"}).dropna(subset=["open"])
    last1 = df1.index.max()
    keep = (bars.index + pd.Timedelta(minutes=3) <= now) & (bars.index + pd.Timedelta(minutes=2) <= last1)
    return bars[keep]


def add_features(bars):
    b = bars.copy()
    b["date"] = b.index.date
    d = b["date"]
    hlc3 = (b.high + b.low + b.close) / 3
    b["vwap"] = (hlc3 * b.volume).groupby(d).cumsum() / b.volume.groupby(d).cumsum()
    b["ema"] = b.close.ewm(span=EMA_LEN, adjust=False).mean()
    b["vol_avg"] = b.volume.rolling(VOL_AVG_LEN).mean()
    tr = pd.concat([b.high - b.low, (b.high - b.close.shift()).abs(),
                    (b.low - b.close.shift()).abs()], axis=1).max(axis=1)
    b["atr"] = tr.ewm(alpha=1 / ATR_LEN, adjust=False).mean()
    delta = b.close.diff()
    up = delta.clip(lower=0).ewm(alpha=1 / RSI_LEN, adjust=False).mean()
    dn = (-delta.clip(upper=0)).ewm(alpha=1 / RSI_LEN, adjust=False).mean()
    b["rsi"] = 100 - 100 / (1 + up / dn.replace(0, np.nan))

    start = b.index.to_series().groupby(d).transform("min")
    b["mins"] = (b.index.to_series() - start).dt.total_seconds() / 60
    in_or = b.mins < OBS_MINS
    b["or_high"] = b.high.where(in_or).groupby(d).transform("max")
    b["or_low"] = b.low.where(in_or).groupby(d).transform("min")
    b["rng"] = b.or_high - b.or_low

    rng_ok = (b.rng >= b.atr * MIN_RNG_ATR) & (b.rng <= b.atr * MAX_RNG_ATR)
    vol_ok = b.volume >= b.vol_avg * VOL_MULT
    base = (b.mins >= OBS_MINS) & (b.mins < CUTOFF_MIN) & rng_ok & vol_ok
    b["buy"] = base & (b.close > b.or_high) & (b.close > b.vwap) & (b.close > b.ema) & (b.close > b.open)
    b["sell"] = base & (b.close < b.or_low) & (b.close < b.vwap) & (b.close < b.ema) & (b.close < b.open)
    return b


def find_signal(b, today):
    t = b[(b.date == today) & (b.buy | b.sell)]   # only ONE signal per day (like `done` in Pine)
    return None if t.empty else t.iloc[0]


def buy_score(side, r):
    """0-100 heuristic score. RSI 30 + volume 25 + trend 20 + candle body 15 + range 10."""
    rsi = r.rsi if side == "BUY" else 100 - r.rsi
    if 55 <= rsi <= 68:
        s_rsi = 30
    elif 68 < rsi <= 75:
        s_rsi = 20
    elif 50 <= rsi < 55:
        s_rsi = 18
    elif rsi > 75:
        s_rsi = 8
    else:
        s_rsi = 5
    vr = r.volume / r.vol_avg if r.vol_avg else 0
    s_vol = min(vr / (VOL_MULT * 2), 1) * 25
    sgn = 1 if side == "BUY" else -1
    s_trend = sum(min(max(sgn * (r.close - x) / (0.5 * r.atr), 0), 1) * 10 for x in (r.vwap, r.ema))
    full = r.high - r.low
    s_body = (abs(r.close - r.open) / full * 15) if full > 0 else 0
    ra = r.rng / r.atr if r.atr else 0
    s_rng = 10 if 0.8 <= ra <= 4 else 5
    total = round(s_rsi + s_vol + s_trend + s_body + s_rng)
    label = "Strong" if total >= 75 else ("Good" if total >= 60 else "Weak")
    if side == "BUY":
        zone = "Overbought" if rsi > 75 else "Bullish" if rsi >= 55 else "Neutral" if rsi >= 45 else "Weak"
    else:
        zone = "Oversold" if rsi > 75 else "Bearish" if rsi >= 55 else "Neutral" if rsi >= 45 else "Weak"
    return total, label, zone


# ============================= Telegram =============================
def tg_send(text, url=None, reply_to=None):
    if not BOT_TOKEN or not CHAT_ID:
        print("----- (Telegram not configured, printing) -----\n" + html.unescape(text) + "\n")
        return None
    payload = {"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML",
               "disable_web_page_preview": True}
    if url:
        payload["reply_markup"] = json.dumps({"inline_keyboard": [[{"text": "📈 Open in trading app", "url": url}]]})
    if reply_to:
        payload["reply_to_message_id"] = reply_to
        payload["allow_sending_without_reply"] = True
    try:
        r = requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage", data=payload, timeout=20)
        return r.json().get("result", {}).get("message_id")
    except Exception as e:
        print("Telegram error:", e)
        return None


def p(x):
    return f"₹{x:,.2f}"


def build_alert(sym, side, r, ctx, today_bars):
    entry = r.or_high if side == "BUY" else r.or_low
    sl = r.or_low if side == "BUY" else r.or_high
    k = 1 if side == "BUY" else -1
    t1, t2, t3 = (entry + k * r.rng * i for i in (1, 2, 3))
    score, label, zone = buy_score(side, r)
    vr = r.volume / r.vol_avg
    upto = today_bars.loc[:r.name]
    up_vol = upto.volume.where(upto.close >= upto.open, 0).sum()
    buy_pct = up_vol / upto.volume.sum() * 100 if upto.volume.sum() else 50
    flag, inst = ctx.institution(sym, vr)
    deliv = ctx.deliv.get(sym)
    icon = "🟢" if side == "BUY" else "🔴"
    text = (
        f"{icon} <b>{side} SIGNAL - {html.escape(sym)}</b>  ({r.name:%H:%M})\n"
        f"Price (LTP): <b>{p(r.close)}</b>\n"
        f"Observation/Entry: {p(entry)}\n"
        f"Stop Loss: {p(sl)}\n"
        f"Target 1: {p(t1)}\nTarget 2: {p(t2)}\nTarget 3: {p(t3)}\n\n"
        f"RSI({RSI_LEN}): {r.rsi:.1f} ({zone})\n"
        f"Score: <b>{score}/100 - {label}</b>\n\n"
        f"Volume: {vr:.1f}x avg | Candle-colour split today: Buy {buy_pct:.0f}% / Sell {100 - buy_pct:.0f}%\n"
        f"{'Volume side: BUYING volume' if side == 'BUY' else 'Volume side: SELLING volume'}\n"
        f"Delivery % (prev day): {f'{deliv:.1f}' if deliv else 'n/a'}\n"
        f"{flag}Large deals (latest NSE data):\n{inst}\n\n"
        f"FII/DII (latest): {ctx.fii_line()}"
    )
    return text, dict(entry=entry, sl=sl, t=[t1, t2, t3])


# ============================= tracking SL / targets =============================
def track(sym, sig, b, url):
    last = pd.Timestamp(sig["last_checked"])
    new = b[b.index > last]
    for ts, r in new.iterrows():
        sig["last_checked"] = ts.isoformat()
        buy = sig["side"] == "BUY"
        if (buy and r.low <= sig["sl"]) or (not buy and r.high >= sig["sl"]):
            done = f" (after Target {max(sig['hits'])} was hit)" if sig["hits"] else ""
            loss = abs(sig["entry"] - sig["sl"])
            tg_send(f"🛑 <b>STOP LOSS HIT - {html.escape(sym)}</b>{done}\n"
                    f"SL: {p(sig['sl'])} | Entry: {p(sig['entry'])}\n"
                    f"Risk per share: {p(loss)}\n"
                    f"Tap the quoted message above to see the original alert and price.",
                    url, reply_to=sig.get("msg_id"))
            sig["status"] = "closed"
            return
        for i, tv in enumerate(sig["t"], 1):
            if i not in sig["hits"] and ((buy and r.high >= tv) or (not buy and r.low <= tv)):
                sig["hits"].append(i)
                tg_send(f"🎯 <b>TARGET {i} HIT - {html.escape(sym)}</b>\nTarget: {p(tv)}", url,
                        reply_to=sig.get("msg_id"))
        if 3 in sig["hits"]:
            sig["status"] = "closed"
            return


# ============================= main loop =============================
def load_state():
    today = str(datetime.now(IST).date())
    try:
        with open(STATE_FILE) as f:
            s = json.load(f)
        if s.get("date") == today:
            return s
    except Exception:
        pass
    return {"date": today, "signals": {}, "ctx_sent": False}


def save_state(s):
    with open(STATE_FILE, "w") as f:
        json.dump(s, f)


def process(sym, df1, state, ctx, now):
    bars = to_3m(df1, now)
    if len(bars) < 5:
        return
    b = add_features(bars)
    today = now.date()
    url = TRADE_APP_URL.format(symbol=quote(sym))
    sig = state["signals"].get(sym)
    if sig and sig["status"] == "open":
        track(sym, sig, b, url)
    elif sig is None:
        r = find_signal(b, today)
        if r is None:
            return
        side = "BUY" if r.buy else "SELL"
        if now - (r.name + timedelta(minutes=3)) > timedelta(minutes=7):
            state["signals"][sym] = {"status": "stale"}       # old signal, don't alert
            return
        text, lv = build_alert(sym, side, r, ctx, b[b.date == today])
        msg_id = tg_send(text, url)
        state["signals"][sym] = {"status": "open", "side": side, "entry": lv["entry"],
                                 "sl": lv["sl"], "t": lv["t"], "hits": [], "msg_id": msg_id,
                                 "last_checked": (r.name + timedelta(minutes=0)).isoformat()}


def run_cycle(state, universe, ctx):
    now = datetime.now(IST)
    ctx.refresh()
    if not state["ctx_sent"]:
        tg_send(f"🌅 <b>Market context</b>\nFII/DII (latest NSE data): {ctx.fii_line()}\n"
                f"Scanning {len(universe)} NSE stocks on 3m candles.")
        state["ctx_sent"] = True
    for i in range(0, len(universe), 40):
        batch = universe[i:i + 40]
        try:
            frames = fetch(batch)
        except Exception as e:
            print("fetch error:", e)
            continue
        for sym, df1 in frames.items():
            try:
                process(sym, df1, state, ctx, now)
            except Exception as e:
                print(sym, "error:", e)
    save_state(state)


def in_alert_window(now):
    if now.weekday() >= 5:
        return False
    return ALERT_START <= (now.hour, now.minute) <= ALERT_END


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", action="store_true", help="send a test Telegram message")
    ap.add_argument("--once", action="store_true", help="run one scan and exit")
    ap.add_argument("--stop-at", default="", help="HH:MM IST, exit at this time (for GitHub Actions)")
    args = ap.parse_args()
    if args.test:
        tg_send("✅ OBS scanner test message", TRADE_APP_URL.format(symbol="RELIANCE"))
        return

    nse = NSE()
    ctx = Context(nse)
    universe = load_universe(nse)
    print(f"Universe: {len(universe)} symbols")
    stop = tuple(int(x) for x in args.stop_at.split(":")) if args.stop_at else None
    while True:
        now = datetime.now(IST)
        if stop and (now.hour, now.minute) >= stop:
            print("Stop time reached, exiting.")
            return
        if not in_alert_window(now):
            if args.once:
                print("Outside 9:15-15:40 IST window.")
                return
            time.sleep(60)
            continue
        state = load_state()
        run_cycle(state, universe, ctx)
        if args.once:
            return
        now = datetime.now(IST)
        nxt = now.replace(second=20, microsecond=0)
        nxt -= timedelta(minutes=nxt.minute % 3)
        if nxt <= now:
            nxt += timedelta(minutes=3)
        time.sleep(max((nxt - now).total_seconds(), 5))


if __name__ == "__main__":
    main()
