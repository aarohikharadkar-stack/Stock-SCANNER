
# Agent Indicator - Call / Put Option Signals (Upstox data) -> Telegram
# Nifty 50 stocks, Nifty, BankNifty, Crude Oil, Natural Gas, Gold
# इसके साथ agent_indicator_v2.py भी उसी repo में होनी चाहिए
# केवल Observation के लिए, यह निवेश सलाह नहीं है

import gzip
import json
import os
import sys
import time
import traceback
from datetime import datetime, timedelta
from urllib.parse import quote

import pandas as pd
import requests

import agent_indicator_v2 as ai

# ================= SETTINGS =================
MCX = ["CRUDEOIL", "NATURALGAS", "GOLD"]
NSE_INDEX = ["NIFTY", "BANKNIFTY"]
MCX_CUTOFF_MINUTES = 885 # MCX में रात 11:45 तक signal
SL_CANDLES = 10 # premium SL = पिछली 10 candle का low
MIN_SL_PCT = 5 # SL कम से कम 5% दूर
MAX_SL_PCT = 30 # SL ज़्यादा से ज़्यादा 30% दूर
MIN_RATING = 0 # 7 करें तो सिर्फ 7/10 या ऊपर
ai.STATE_FILE = "option_state.json"
# ============================================

TOKEN = next((os.getenv(n).strip() for n in (
    "UPSTOX_ANALYTICS_TOKEN", "UPSTOX_TOKEN", "UPSTOX_ACCESS_TOKEN") if os.getenv(n)), "")
API = "https://api.upstox.com/v3/historical-candle"
MASTER = "https://assets.upstox.com/market-quote/instruments/exchange/{}.json.gz"
HISTORY = {}


def api_candles(url):
    headers = {"Authorization": f"Bearer {TOKEN}", "Accept": "application/json"}
    for _ in range(3):
        time.sleep(0.15)
        r = requests.get(url, headers=headers, timeout=20)
        if r.status_code == 401:
            raise SystemExit("ERROR: Upstox token गलत या expire है")
        if r.status_code == 429:
            time.sleep(10)
            continue
        r.raise_for_status()
        return r.json()["data"]["candles"]
    raise RuntimeError("Upstox rate limit")


def candles(key):
    """पुराने दिन + आज की पूरी हो चुकी 5 minute candles (OI के साथ)."""
    k = quote(key, safe="")
    today = ai.now_ist().date()
    if key not in HISTORY:
        HISTORY[key] = api_candles(f"{API}/{k}/minutes/5/{today - timedelta(days=1)}/{today - timedelta(days=27)}")
    rows = HISTORY[key] + api_candles(f"{API}/intraday/{k}/minutes/5")
    if not rows:
        return pd.DataFrame(columns=["Open", "High", "Low", "Close", "Volume", "OI"])
    df = pd.DataFrame([r[:7] for r in rows], columns=["Time", "Open", "High", "Low", "Close", "Volume", "OI"])
    df = df.set_index(pd.to_datetime(df.pop("Time"), utc=True)).astype(float)
    return ai.clean(df[~df.index.duplicated(keep="last")].sort_index())


# ---------------- Contracts ----------------
def load_master(exchange):
    r = requests.get(MASTER.format(exchange), timeout=90)
    r.raise_for_status()
    return json.loads(gzip.decompress(r.content))


def expiry_date(item):
    value = item.get("expiry")
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value / 1000, ai.IST).date()
    return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()


def contracts(master, segment, symbol, types):
    today = ai.now_ist().date()
    out = []
    for x in master:
        if x.get("segment") != segment or x.get("instrument_type") not in types:
            continue
        if symbol not in (x.get("underlying_symbol"), x.get("asset_symbol")):
            continue
        day = expiry_date(x)
        if day > today: # expiry वाले दिन अगला contract
            out.append((day, x))
    return sorted(out, key=lambda p: p[0])


def build_universe():
    """हर underlying: data की key, options की list, TradingView symbol."""
    nse, mcx = load_master("NSE"), load_master("MCX")
    stocks = ai.fetch_list("ind_nifty50list.csv") or ai.BACKUP["NIFTY50"].split()
    items = []
    for sym in stocks:
        opts = contracts(nse, "NSE_FO", sym, ("CE", "PE"))
        if not opts:
            continue
        key = opts[0][1].get("underlying_key")
        items.append({"name": sym, "key": key, "opts": opts, "open": "09:15", "cutoff": None,
                      "tv": "NSE:" + sym.replace("&", "_").replace("-", "_"), "lot": True})
    for master, exchange, segment, symbols in ((nse, "NSE", "NSE_FO", NSE_INDEX), (mcx, "MCX", "MCX_FO", MCX)):
        for sym in symbols:
            opts = contracts(master, segment, sym, ("CE", "PE"))
            futs = contracts(master, segment, sym, ("FUT",))
            if not opts or not futs:
                print("Contract नहीं मिला:", sym)
                continue
            fut = next((f for d, f in futs if d >= opts[0][0]), futs[0][1])
            is_mcx = exchange == "MCX"
            items.append({"name": sym, "key": fut["instrument_key"], "opts": opts,
                          "open": "09:00" if is_mcx else "09:15",
                          "cutoff": MCX_CUTOFF_MINUTES if is_mcx else None,
                          "tv": f"{exchange}:{sym}1!", "lot": not is_mcx})
    return items


def pick_option(item, side, price):
    kind = "CE" if side == 1 else "PE"
    nearest = item["opts"][0][0]
    choices = [x for d, x in item["opts"] if d == nearest and x["instrument_type"] == kind]
    if not choices:
        return None, None
    return min(choices, key=lambda x: abs(float(x["strike_price"]) - price)), nearest


# ---------------- Option analysis ----------------
def option_data(df, sig_time):
    """Signal के समय का premium, SL, target, volume, OI buildup."""
    past = df[df.index <= sig_time]
    today = past[past.index.date == sig_time.date()]
    if today.empty or today["Volume"].sum() <= 0 or sig_time - today.index[-1] > pd.Timedelta(minutes=10):
        return None
    last = today.iloc[-1]
    entry = float(last["Close"])
    low = float(past["Low"].iloc[-SL_CANDLES:].min())
    risk = min(max(entry - low, entry * MIN_SL_PCT / 100), entry * MAX_SL_PCT / 100)
    before = past[past.index.date < sig_time.date()]
    buildup, oi_change = "डेटा नहीं", None
    if not before.empty and before["OI"].iloc[-1] > 0:
        price_up = entry >= before["Close"].iloc[-1]
        oi_change = (last["OI"] - before["OI"].iloc[-1]) / before["OI"].iloc[-1] * 100
        if oi_change >= 0:
            buildup = "🟢 Long Buildup" if price_up else "🔴 Short Buildup"
        else:
            buildup = "🟢 Short Covering" if price_up else "🔴 Long Unwinding"
    spread = today["High"] - today["Low"]
    share = ((today["Close"] - today["Low"]) / spread.where(spread > 0)).fillna(0.5)
    day_vol = float(today["Volume"].sum())
    return {"ts": today.index[-1], "entry": entry, "sl": entry - risk,
            "targets": [entry + risk * k for k in ai.RR], "vol": float(last["Volume"]),
            "day_vol": day_vol, "buy": float((today["Volume"] * share).sum()),
            "oi": float(last["OI"]), "oi_change": oi_change, "buildup": buildup}


def option_text(item, opt, expiry, sig, data, score):
    side = sig["side"]
    head = "🟢 CALL (CE) BUY" if side == 1 else "🔴 PUT (PE) BUY"
    label = "💪 STRONG" if score >= 8 else "👍 GOOD" if score >= 6 else "⚠️ WEAK"
    name = f"{item['name']} {float(opt['strike_price']):g} {opt['instrument_type']}"
    t = data["targets"]
    buy_pct = data["buy"] / data["day_vol"]
    oi_text = "" if data["oi_change"] is None else f" ({data['oi_change']:+.1f}%)"
    lines = [
        f"🔔 {ai.INDICATOR_NAME} - OPTION",
        head,
        f"📌 {name} | Expiry {expiry:%d-%m-%Y}",
        f"🕒 {sig['ts'] + pd.Timedelta(minutes=5):%d-%m-%Y %H:%M} | 5 मिनट",
        f"⭐ Rating: {score}/10 {label}",
        "",
        f"Buy Observation @ ₹{data['entry']:.2f}",
        f"Ref SL @ ₹{data['sl']:.2f}",
        f"Ref Target 1 (1:{ai.RR[0]}) @ ₹{t[0]:.2f}",
        f"Ref Target 2 (1:{ai.RR[1]}) @ ₹{t[1]:.2f}",
        f"Ref Target 3 (1:{ai.RR[2]}) @ ₹{t[2]:.2f}",
    ]
    lot = opt.get("lot_size")
    if item["lot"] and lot:
        lines.append(f"1 Lot ({lot:g}): ₹{data['entry'] * lot:,.0f} | SL पर नुकसान ₹{(data['entry'] - data['sl']) * lot:,.0f}")
    lines += [
        "",
        f"Underlying: {sig['close']:.2f} ({'ऊपर' if side == 1 else 'नीचे'} टूटा {sig['obs']:.2f})",
        f"Underlying Volume: {sig['ratio']:.1f}x average | RSI {sig['rsi']:.1f}",
        "",
        "📊 OPTION VOLUME",
        f"5 मिनट: {data['vol']:,.0f} | आज: {data['day_vol']:,.0f}",
        f"Buying {buy_pct:.0%} | Selling {1 - buy_pct:.0%} (अनुमान)",
        f"OI: {data['oi']:,.0f}{oi_text}",
        f"Buildup: {data['buildup']}",
        "",
        "सिर्फ observation, सलाह नहीं",
    ]
    return "\n".join(lines)


# ---------------- Scan ----------------
def market_open(item):
    now = ai.now_ist().strftime("%H:%M")
    end = "23:59" if item["open"] == "09:00" else "15:40"
    return item["open"] <= now <= end


def scan(items, state):
    ok = 0
    for trade in state["trades"]:
        try:
            if not trade["done"]:
                ai.track(trade, candles(trade["ticker"]))
            ai.flush(trade)
        except Exception:
            traceback.print_exc()

    for item in items:
        if item["name"] in state["sent"] or not market_open(item):
            continue
        try:
            df = candles(item["key"])
            if len(df) <= 300:
                continue
            ok += 1
            sig = ai.today_signal(df, item["open"], item["cutoff"])
            if not sig:
                continue
            fresh = sig["ts"] + pd.Timedelta(minutes=5) >= pd.Timestamp(ai.now_ist()) - pd.Timedelta(minutes=20)
            score = ai.rating(sig)
            if not fresh or score < MIN_RATING:
                state["sent"].append(item["name"])
                continue
            opt, expiry = pick_option(item, sig["side"], sig["close"])
            if not opt:
                continue
            opt_df = candles(opt["instrument_key"])
            data = option_data(opt_df, sig["ts"])
            if not data:
                print("Option में volume नहीं:", item["name"])
                continue
            msg_id = ai.send(option_text(item, opt, expiry, sig, data, score), item["tv"])
            if msg_id is None:
                continue
            state["sent"].append(item["name"])
            trade = {"ticker": opt["instrument_key"],
                     "name": f"{item['name']} {float(opt['strike_price']):g} {opt['instrument_type']}",
                     "tv": item["tv"], "side": 1, "sl": data["sl"], "targets": data["targets"],
                     "hit": 0, "done": False, "queue": [], "msg_id": msg_id,
                     "last": data["ts"].isoformat()}
            ai.track(trade, opt_df)
            ai.flush(trade)
            state["trades"].append(trade)
            ai.save_state(state)
        except Exception:
            print("Error in", item["name"])
            traceback.print_exc()
    ai.save_state(state)
    return ok


def test_run(items):
    lines = [f"🔔 {ai.INDICATOR_NAME} - OPTION", "✅ Test", f"Underlying मिले: {len(items)}"]
    names = {i["name"] for i in items}
    for sym in NSE_INDEX + MCX:
        lines.append(f"{sym}: {'ठीक' if sym in names else '❌ contract नहीं मिला'}")
    for item in [i for i in items if i["name"] in ("RELIANCE", "CRUDEOIL")]:
        lines.append(f"{item['name']} candles: {len(candles(item['key']))}")
    if ai.send("\n".join(lines)) is None:
        sys.exit("ERROR: Telegram message नहीं गया")


def main():
    if not ai.BOT_TOKEN or not ai.CHAT_ID:
        sys.exit("ERROR: TELEGRAM_BOT_TOKEN और TELEGRAM_CHAT_ID secrets डालें")
    if not TOKEN:
        sys.exit("ERROR: UPSTOX_ANALYTICS_TOKEN secret नहीं मिला")

    if os.getenv("TEST_MODE") == "true":
        test_run(build_universe())
        return

    now = ai.now_ist()
    hh, mm = map(int, os.getenv("RUN_UNTIL", "23:58").split(":"))
    stop = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if now.weekday() >= 5 or now >= stop:
        print("अभी market session नहीं है")
        return
    start = now.replace(hour=9, minute=5, second=20, microsecond=0)
    if now < start:
        time.sleep((start - now).total_seconds())

    items = build_universe()
    state = ai.load_state()
    if not state["started"]:
        state["started"] = ai.send(f"🔔 {ai.INDICATOR_NAME} - OPTION\n▶️ Scanner शुरू: {len(items)} underlying") is not None
        ai.save_state(state)

    while ai.now_ist() < stop:
        try:
            print(f"{ai.now_ist():%H:%M} scan: {scan(items, state)}")
        except Exception:
            traceback.print_exc()
        t = ai.now_ist()
        wait = 300 - (t.minute % 5 * 60 + t.second) + 15
        if t + timedelta(seconds=wait) >= stop:
            break
        time.sleep(wait)


if __name__ == "__main__":
    main()

