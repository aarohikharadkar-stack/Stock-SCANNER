"""
आपके इंडिकेटर पर Option अलर्ट: BUY सिग्नल -> CALL (CE), SELL सिग्नल -> PUT (PE)
यह पहले शेयर वाला scanner (signal_scanner.py) चलाता है, फिर option देखता है।
"""
import gzip
import json
import os
import time
from datetime import datetime, timedelta
from urllib.parse import quote

import pandas as pd
import requests

import signal_scanner as s

TOKEN = os.getenv("UPSTOX_ANALYTICS_TOKEN", "").strip()
SEND_PUT = True            # PUT अलर्ट नहीं चाहिए तो False
MIN_OPTION_VOLUME = 0      # कम volume वाले option छोड़ने हों तो बढ़ाएँ
API = "https://api.upstox.com/v2"
MASTER = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"

INDEX_KEYS = {
    "^NSEI": "NSE_INDEX|Nifty 50",
    "^NSEBANK": "NSE_INDEX|Nifty Bank",
    "^BSESN": "BSE_INDEX|SENSEX",
    "NIFTY_FIN_SERVICE.NS": "NSE_INDEX|Nifty Fin Service",
    "NIFTY_MID_SELECT.NS": "NSE_INDEX|NIFTY MID SELECT",
}

def api(path, **params):
    r = requests.get(API + path, params=params, timeout=20, headers={
        "Accept": "application/json", "Authorization": f"Bearer {TOKEN}"})
    if r.status_code == 401:
        raise PermissionError("Upstox token गलत है या expire हो गया")
    r.raise_for_status()
    time.sleep(0.2)
    return r.json().get("data") or []

def stock_keys():
    r = requests.get(MASTER, timeout=60)
    r.raise_for_status()
    rows = json.loads(gzip.decompress(r.content))
    return {x["trading_symbol"] + ".NS": x["instrument_key"] for x in rows
            if x.get("segment") == "NSE_EQ" and x.get("instrument_type") == "EQ"}

def pick_option(key, side):
    """सबसे नज़दीकी expiry का ATM option; F&O न हो तो None"""
    today = datetime.now(s.IST).date().isoformat()
    expiries = sorted({c["expiry"] for c in api("/option/contract", instrument_key=key)
                       if c["expiry"] >= today})
    if not expiries:
        return None
    chain = api("/option/chain", instrument_key=key, expiry_date=expiries[0])
    if not chain:
        return None
    row = min(chain, key=lambda x: abs(x["strike_price"] - x["underlying_spot_price"]))
    opt = row.get("call_options" if side == "BUY" else "put_options") or {}
    md = opt.get("market_data") or {}
    if not md.get("ltp"):
        return None
    delta = abs((opt.get("option_greeks") or {}).get("delta") or 0.5)
    return {"strike": row["strike_price"], "expiry": expiries[0], "delta": delta,
            "ikey": opt.get("instrument_key"), "ltp": md["ltp"], "volume": md.get("volume") or 0,
            "oi": md.get("oi") or 0, "prev_oi": md.get("prev_oi") or 0,
            "today": expiries[0] == today}

MCX_MASTER = "https://assets.upstox.com/market-quote/instruments/exchange/MCX.json.gz"
MCX_NAMES = {"CL=F": "CRUDEOIL", "NG=F": "NATURALGAS", "GC=F": "GOLD"}

def mcx_rows():
    r = requests.get(MCX_MASTER, timeout=60)
    r.raise_for_status()
    return json.loads(gzip.decompress(r.content))

def quotes(keys):
    data = api("/market-quote/quotes", instrument_key=",".join(keys))
    return {q["instrument_token"]: q for q in data.values()} if data else {}

def pick_mcx(rows, commodity, side):
    """MCX का सबसे नज़दीकी expiry वाला ATM option (भाव रुपये में)"""
    today = datetime.now(s.IST).date()
    day = lambda x: datetime.fromtimestamp(x["expiry"] / 1000, s.IST).date()
    mine = [x for x in rows if x.get("segment") == "MCX_FO" and x.get("expiry")
            and x.get("trading_symbol", "").split(" ")[0] == commodity and day(x) >= today]
    kind = "CE" if side == "BUY" else "PE"
    options = [x for x in mine if x.get("instrument_type") == kind]
    if not options:
        return None
    expiry = min(day(x) for x in options)
    futures = sorted((x for x in mine if x.get("instrument_type") == "FUT" and day(x) >= expiry), key=day)
    if not futures:
        return None
    fkey = futures[0]["instrument_key"]
    spot = (quotes([fkey]).get(fkey) or {}).get("last_price")
    if not spot:
        return None
    best = min((x for x in options if day(x) == expiry), key=lambda x: abs(x["strike_price"] - spot))
    okey = best["instrument_key"]
    q = quotes([okey]).get(okey) or {}
    if not q.get("last_price"):
        return None
    return {"strike": best["strike_price"], "expiry": expiry.isoformat(), "delta": 0.5, "ikey": okey,
            "ltp": q["last_price"], "volume": q.get("volume") or 0, "oi": q.get("oi") or 0,
            "prev_oi": None, "today": expiry == today, "spot": spot}

def mcx_future(rows, commodity):
    """वह future जिस पर सबसे नज़दीकी option बनता है"""
    today = datetime.now(s.IST).date()
    day = lambda x: datetime.fromtimestamp(x["expiry"] / 1000, s.IST).date()
    mine = [x for x in rows if x.get("segment") == "MCX_FO" and x.get("expiry")
            and x.get("trading_symbol", "").split(" ")[0] == commodity and day(x) >= today]
    opt = [day(x) for x in mine if x.get("instrument_type") == "CE"]
    first = min(opt) if opt else today
    fut = sorted((x for x in mine if x.get("instrument_type") == "FUT" and day(x) >= first), key=day)
    return fut[0]["instrument_key"] if fut else None

def mcx_candles(key):
    """MCX future की candle, रुपये में"""
    now = datetime.now(s.IST)
    unit, days = ("minutes/15", 28) if s.TIMEFRAME == "15m" else ("hours/1", 85)
    k = quote(key, safe="")
    rows = []
    for path in (f"/historical-candle/{k}/{unit}/{now.date()}/{now.date() - timedelta(days=days)}",
                 f"/historical-candle/intraday/{k}/{unit}"):
        r = requests.get("https://api.upstox.com/v3" + path, timeout=20, headers={
            "Accept": "application/json", "Authorization": f"Bearer {TOKEN}"})
        if r.status_code == 401:
            raise PermissionError("Upstox token गलत है या expire हो गया")
        r.raise_for_status()
        rows += (r.json().get("data") or {}).get("candles") or []
        time.sleep(0.2)
    if not rows:
        return None
    df = pd.DataFrame([c[:6] for c in rows],
                      columns=["Time", "Open", "High", "Low", "Close", "Volume"])
    df.index = pd.to_datetime(df.pop("Time"), utc=True).dt.tz_convert(s.IST)
    return df[~df.index.duplicated(keep="last")].sort_index()

def use_mcx(data):
    """डॉलर वाला commodity data हटाकर MCX का data लगाएँ"""
    wanted = [x for x in MCX_NAMES if x in data]
    for x in wanted:
        del data[x]                 # MCX न मिले तो भी डॉलर वाला अलर्ट नहीं
    if not wanted or not TOKEN:
        return data
    try:
        rows = mcx_rows()
        for x in wanted:
            key = mcx_future(rows, MCX_NAMES[x])
            df = mcx_candles(key) if key else None
            if df is not None:
                data[x] = s.closed_only(df, x)
    except Exception as e:
        print("MCX data error:", e)
    return data

OB_ALERTS = True       # नया Order Block बनने पर अलग अलर्ट
OB_PERIODS = 5         # आपकी TradingView script वाली settings
OB_THRESHOLD = 0.0
OB_USE_WICKS = False

def order_blocks(d):
    """Order Block Finder (wugamlo) के नियम; {candle: [(BULL/BEAR, high, low, OB का समय)]}"""
    o, h, l, c = (d[k].to_numpy() for k in ("Open", "High", "Low", "Close"))
    n, out = OB_PERIODS, {}
    for i in range(n + 1, len(d)):
        j = i - n - 1                              # OB वाली candle
        if abs(c[j] - c[i - 1]) / c[j] * 100 < OB_THRESHOLD:
            continue
        after_o, after_c = o[i - n:i], c[i - n:i]
        if c[j] < o[j] and (after_c > after_o).all():
            out[i] = ("BULL", h[j] if OB_USE_WICKS else o[j], l[j], d.index[j])
        elif c[j] > o[j] and (after_c < after_o).all():
            out[i] = ("BEAR", h[j], l[j] if OB_USE_WICKS else o[j], d.index[j])
    return out

def ob_message(name, block, price):
    kind, high, low, t = block
    head = "🟩 Bullish Order Block" if kind == "BULL" else "🟥 Bearish Order Block"
    return "\n".join([
        f"{head} — {name}",
        f"Zone: {low:,.2f} – {high:,.2f}",
        f"बीच का भाव (Avg): {(high + low) / 2:,.2f}",
        f"अभी का भाव: {price:,.2f} | TF: {s.TIMEFRAME}",
        f"OB candle: {t:%d-%b %H:%M}",
        "ℹ️ यह BUY/SELL सिग्नल नहीं, सिर्फ़ zone है",
    ])

def latest_zones(d):
    last = {}
    for block in order_blocks(d).values():
        last[block[0]] = block
    lines = []
    for kind, label in (("BULL", "🟩 Bullish OB"), ("BEAR", "🟥 Bearish OB")):
        if kind in last:
            lines.append(f"{label}: {last[kind][2]:,.2f} – {last[kind][1]:,.2f}")
    return "\n".join(lines)

def message(name, side, o, d):
    x = d.iloc[-1]
    score, breakout = s.score(x, side)
    kind = "CE" if side == "BUY" else "PE"
    head = "🟢🟢 CALL BUY" if side == "BUY" else "🔴🔴 PUT BUY"
    sign = 1 if side == "BUY" else -1
    spot = o.get("spot") or x.Close
    risk = x.atr * 1.5 * spot / x.Close      # commodity में डॉलर से रुपये के भाव पर
    step = risk * o["delta"]                 # premium पर अंदाज़न असर
    p = o["ltp"]
    lines = [
        f"{head} — {name}",
        f"Strike: {o['strike']:g} {kind} | Expiry: {o['expiry']} | TF: {s.TIMEFRAME}",
        f"Premium: ₹{p:,.2f}",
        f"🎯 T1: {p + step:,.2f} | T2: {p + 2 * step:,.2f} | T3: {p + 3 * step:,.2f}",
        f"🛑 Stop Loss: {max(p - step, p * 0.5):,.2f}",
        "",
        f"{'MCX Future' if 'spot' in o else 'Spot'}: {spot:,.2f}",
        f"Spot T1/T2/T3: {spot + sign * risk:,.2f} / {spot + sign * 2 * risk:,.2f} / {spot + sign * 3 * risk:,.2f}",
        f"Spot SL: {spot - sign * risk:,.2f}",
        f"📊 Option Volume: {o['volume']:,.0f} | OI: {o['oi']:,.0f}"
        + (f" (बदलाव {o['oi'] - o['prev_oi']:+,.0f})" if o["prev_oi"] is not None else ""),
    ]
    if x.vavg > 0 and x.Volume > 0:
        ratio = x.Volume / x.vavg
        lines.append(f"📊 Stock Volume: औसत का {ratio:.1f}x {'✅ ज़्यादा' if ratio > 1.5 else ''}")
    lines.append(f"⭐ Score: {score}/10" + (" 🚀 breakout" if breakout else ""))
    if o["today"]:
        lines.append("⚠️ आज expiry है, जोखिम बहुत ज़्यादा")
    lines.append(f"Candle: {d.index[-1]:%d-%b %H:%M}")
    zones = latest_zones(d)
    if zones:
        lines.append(zones)
    return "\n".join(lines)

def scan_options(cache):
    now = datetime.now(s.IST)
    minute = now.hour * 60 + now.minute
    nse_open = 9 * 60 + 15 <= minute <= 15 * 60 + 30
    mcx_open = 9 * 60 <= minute <= 23 * 60 + 40
    if now.weekday() >= 5 or not (nse_open or mcx_open):
        return                               # बाज़ार बंद हो तो option अलर्ट नहीं
    try:
        with open(s.STATE_FILE) as f:
            sent = json.load(f)
    except (OSError, ValueError):
        sent = []
    keys, mcx, count = None, None, 0
    names = {}
    for items in s.WATCHLIST.values():
        for name, symbol in items.items():
            names.setdefault(symbol, name)

    for tf, data in cache.items():
        s.TIMEFRAME = tf
        mins = {"15m": 15, "1h": 60}[tf]
        for symbol, name in names.items():
            try:
                df = data.get(symbol)
                commodity = MCX_NAMES.get(symbol)
                if df is None or len(df) < 100 or not (mcx_open if commodity else nse_open):
                    continue
                d = s.indicators(df)
                if OB_ALERTS:
                    blocks = order_blocks(d)
                    for i in range(len(d) - 4, len(d)):
                        block = blocks.get(i)
                        if block is None:
                            continue
                        t = d.index[i]
                        if datetime.now(s.IST) - (t + timedelta(minutes=mins)) > s.MAX_AGE:
                            continue
                        state = f"OB|{symbol}|{tf}|{t.date().isoformat()}|{block[0]}"
                        if state not in sent and s.send(ob_message(name, block, d.Close.iloc[i])):
                            sent.append(state)
                            count += 1
                            time.sleep(1.2)
                signals = s.fresh_signals(d)
                for i in range(len(d) - 4, len(d)):
                    side = signals.get(i)
                    if side is None or (side == "SELL" and not SEND_PUT):
                        continue
                    t = d.index[i]
                    if datetime.now(s.IST) - (t + timedelta(minutes=mins)) > s.MAX_AGE:
                        continue
                    state = f"OPT|{symbol}|{tf}|{t.date().isoformat()}|{side}"
                    if state in sent:
                        continue
                    if commodity:
                        mcx = mcx or mcx_rows()
                        o = pick_mcx(mcx, commodity, side)
                    else:
                        key = INDEX_KEYS.get(symbol)
                        if key is None:
                            if symbol.startswith(("^", "NIFTY_")):
                                continue
                            keys = keys or stock_keys()
                            key = keys.get(symbol)
                        if key is None:
                            continue
                        o = pick_option(key, side)
                    if o is None or o["volume"] < MIN_OPTION_VOLUME:
                        continue
                    if s.send(message(name, side, o, d.iloc[:i + 1])):
                        sent.append(state)
                        count += 1
                        time.sleep(1.2)
            except PermissionError as e:
                day = f"TOKENWARN|{now.date()}"
                if day not in sent and s.send(f"⚠️ {e}"):
                    sent.append(day)
                print(e)
                break
            except Exception as e:
                print(name, "option error:", e)
        else:
            continue
        break

    with open(s.STATE_FILE, "w") as f:
        json.dump(sent[-6000:], f)
    print("Option + Order Block alerts:", count)

def main():
    cache, original = {}, s.fetch_all
    def fetch_and_keep(symbols):
        cache[s.TIMEFRAME] = use_mcx(original(symbols))
        return cache[s.TIMEFRAME]
    s.fetch_all = fetch_and_keep
    if "COMMODITY (USD)" in s.WATCHLIST:
        s.WATCHLIST["COMMODITY (MCX ₹)"] = s.WATCHLIST.pop("COMMODITY (USD)")
    s.main()
    if TOKEN:
        scan_options(cache)
    else:
        print("UPSTOX_ANALYTICS_TOKEN नहीं मिला")

if __name__ == "__main__":
    main()
