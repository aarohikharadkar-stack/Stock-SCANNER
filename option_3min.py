"""
3 मिनट Option अलर्ट (सिर्फ़ आपके इंडिकेटर): BUY -> CALL, SELL -> PUT
Data सीधे Upstox से। signal_scanner.py और option_scanner.py इसी folder में रहें।
"""
import json
import time
from datetime import datetime, timedelta
from urllib.parse import quote

import pandas as pd
import requests

import option_scanner as o
import signal_scanner as s

TF = 3                                  # मिनट
RUN_FOR = timedelta(hours=5, minutes=40)
MAX_AGE = timedelta(minutes=8)          # इससे पुराना सिग्नल नहीं भेजना
NICE = {"NIFTY 50": "NIFTY 50 (Index)", "BANK NIFTY": "BANKNIFTY (Index)",
        "SENSEX": "SENSEX (Index)", "FIN SERVICE": "FINNIFTY (Index)",
        "MIDCAP SELECT": "MIDCPNIFTY (Index)"}
MIN_SCORE = 7                           # 1. इससे कम score वाले अलर्ट नहीं
NEED_BOTH = True                        # 2. KN और OD दोनों एक दिशा में हों
STOCK_VOL_X = 1.5                       # 4. स्टॉक का volume औसत का इतना गुना
MIN_PREMIUM = 10                        # इससे सस्ते option का अलर्ट नहीं (₹)
MIN_OPTION_VOLUME = 1000                # 4. option का न्यूनतम volume
OB_ALERTS = True                        # नया Order Block बनने पर अलग अलर्ट

def get_candles(path):
    r = requests.get("https://api.upstox.com/v3" + path, timeout=20, headers={
        "Accept": "application/json", "Authorization": f"Bearer {o.TOKEN}"})
    if r.status_code == 401:
        raise PermissionError("Upstox token गलत है या expire हो गया")
    r.raise_for_status()
    time.sleep(0.15)
    return (r.json().get("data") or {}).get("candles") or []

history = {}

def candles(key):
    k, today = quote(key, safe=""), datetime.now(s.IST).date()
    if key not in history:              # पुराना data एक ही बार
        history[key] = get_candles(
            f"/historical-candle/{k}/minutes/{TF}/{today}/{today - timedelta(days=10)}")
    rows = history[key] + get_candles(f"/historical-candle/intraday/{k}/minutes/{TF}")
    if not rows:
        return None
    df = pd.DataFrame([c[:6] for c in rows],
                      columns=["Time", "Open", "High", "Low", "Close", "Volume"])
    df.index = pd.to_datetime(df.pop("Time"), utc=True).dt.tz_convert(s.IST)
    df = df[~df.index.duplicated(keep="last")].sort_index()
    return df[df.index + pd.Timedelta(minutes=TF) <= datetime.now(s.IST)]   # सिर्फ़ पूरी candle

def watch_list():
    """(नाम, symbol, Upstox key, commodity)"""
    stocks, rows = o.stock_keys(), o.mcx_rows()
    out, seen = [], set()
    for items in s.WATCHLIST.values():
        for name, symbol in items.items():
            commodity = o.MCX_NAMES.get(symbol)
            if commodity:
                key = o.mcx_future(rows, commodity)
            else:
                key = o.INDEX_KEYS.get(symbol) or stocks.get(symbol)
            if key and key not in seen:
                seen.add(key)
                out.append((NICE.get(name, name), symbol, key, commodity))
    return out, rows

open_trades = []   # जिन अलर्ट पर नज़र रखनी है

TV_INDEX = {"^NSEI": "NSE:NIFTY", "^NSEBANK": "NSE:BANKNIFTY", "^BSESN": "BSE:SENSEX",
            "NIFTY_FIN_SERVICE.NS": "NSE:CNXFINANCE", "NIFTY_MID_SELECT.NS": "NSE:NIFTY_MID_SELECT"}
TV_MCX = {"CL=F": "MCX:CRUDEOIL1!", "NG=F": "MCX:NATURALGAS1!", "GC=F": "MCX:GOLD1!"}

def chart_url(symbol):
    tv = TV_INDEX.get(symbol) or TV_MCX.get(symbol) or "NSE:" + symbol.replace(".NS", "").replace("-", "_")
    return "https://www.tradingview.com/chart/?symbol=" + quote(tv, safe=":!")

TV_UNDER = {"^NSEI": "NIFTY", "^NSEBANK": "BANKNIFTY", "NIFTY_FIN_SERVICE.NS": "FINNIFTY",
            "NIFTY_MID_SELECT.NS": "MIDCPNIFTY"}

def option_url(symbol, opt, side):
    """TradingView पर उसी option का चार्ट: UNDERLYING + yymmdd + C/P + strike"""
    if symbol in TV_MCX or symbol == "^BSESN" or not opt:
        return None
    under = TV_UNDER.get(symbol) or symbol.replace(".NS", "").replace("-", "_")
    exp = datetime.fromisoformat(opt["expiry"]).strftime("%y%m%d")
    tv = f"NSE:{under}{exp}{'C' if side == 'BUY' else 'P'}{opt['strike']:g}"
    return "https://www.tradingview.com/chart/?symbol=" + quote(tv, safe=":")

def tg(text, reply_to=None, symbol=None, opt_url=None):
    """Telegram message; button 'चार्ट देखें' और hit message मूल अलर्ट का reply बनकर जाता है। message id लौटाता है"""
    if not s.BOT_TOKEN or not s.CHAT_ID:
        print(text, "\n")
        return 1
    data = {"chat_id": s.CHAT_ID, "text": text}
    if reply_to:
        data["reply_to_message_id"] = reply_to
        data["allow_sending_without_reply"] = "true"
    if symbol:
        row = [{"text": "📈 शेयर चार्ट", "url": chart_url(symbol)}]
        if opt_url:
            row.insert(0, {"text": "🎯 Option Premium चार्ट", "url": opt_url})
        data["reply_markup"] = json.dumps({"inline_keyboard": [row]})
    for _ in range(3):
        r = requests.post(f"https://api.telegram.org/bot{s.BOT_TOKEN}/sendMessage", data=data, timeout=20)
        if r.status_code == 429:
            time.sleep(r.json().get("parameters", {}).get("retry_after", 5) + 1)
            continue
        if not r.ok:
            print("Telegram error:", r.status_code, r.text)
            return None
        return r.json()["result"]["message_id"]
    return None

def passes(x, side):
    """(ठीक है?, कारण)"""
    buy = side == "BUY"
    sc, _ = s.score(x, side)
    if sc < MIN_SCORE:
        return False, f"score {sc}"
    if NEED_BOTH:
        kn = x.e5 > x.e13
        od = x.Close > x.filt and x.Close > x.e50
        if (kn and od) != buy and not (not kn and not od and not buy):
            return False, "KN/OD एक दिशा में नहीं"
    if x.vavg > 0 and x.Volume > 0 and x.Volume < STOCK_VOL_X * x.vavg:
        return False, "volume कम"
    return True, ""

def levels(o_, side, x):
    """अलर्ट वाले ही premium टारगेट और Stop Loss"""
    spot = o_.get("spot") or x.Close
    step = x.atr * 1.5 * spot / x.Close * o_["delta"]
    p = o_["ltp"]
    return [p + step, p + 2 * step, p + 3 * step], max(p - step, p * 0.5)

def track_hits():
    """Premium T1/T2/T3 या Stop Loss छूने पर message"""
    if not open_trades:
        return
    q = o.quotes([t["ikey"] for t in open_trades])
    for t in list(open_trades):
        ltp = (q.get(t["ikey"]) or {}).get("last_price")
        if not ltp:
            continue
        msgs = []
        for n, tp in enumerate(t["tps"], 1):
            if n > t["hit"] and ltp >= tp:
                t["hit"] = n
                msgs.append(f"🎯✅ T{n} HIT — {t['name']} {t['label']}\nPremium अभी: ₹{ltp:,.2f} (T{n}: {tp:,.2f})\nEntry: ₹{t['entry']:,.2f}")
        if ltp <= t["sl"]:
            msgs.append(f"🛑❌ STOP LOSS HIT — {t['name']} {t['label']}\nPremium अभी: ₹{ltp:,.2f} (SL: {t['sl']:,.2f})\nEntry: ₹{t['entry']:,.2f}")
            open_trades.remove(t)
        elif t["hit"] == 3 or datetime.now(s.IST) > t["until"]:
            open_trades.remove(t)
        for m in msgs:
            tg(m, reply_to=t["msg"], symbol=t["symbol"], opt_url=t["opt_url"])
            time.sleep(1.1)

def scan(items, rows, sent):
    now = datetime.now(s.IST)
    minute = now.hour * 60 + now.minute
    count = 0
    for name, symbol, key, commodity in items:
        is_open = (9 * 60 <= minute <= 23 * 60 + 54) if commodity else (9 * 60 + 15 <= minute <= 15 * 60 + 36)
        if not is_open:
            continue
        try:
            df = candles(key)
            if df is None or len(df) < 100:
                continue
            d = s.indicators(df)
            if OB_ALERTS:
                blocks = o.order_blocks(d)
                for i in range(len(d) - 2, len(d)):
                    block, t = blocks.get(i), d.index[i]
                    if block is None or datetime.now(s.IST) - (t + timedelta(minutes=TF)) > MAX_AGE:
                        continue
                    state = f"OB3|{symbol}|{t.isoformat()}|{block[0]}"
                    if state not in sent and tg(o.ob_message(name, block, d.Close.iloc[i]), symbol=symbol):
                        sent.add(state)
                        count += 1
                        time.sleep(1.1)
            signals = s.fresh_signals(d)
            for i in range(len(d) - 2, len(d)):
                side, t = signals.get(i), d.index[i]
                if side is None or datetime.now(s.IST) - (t + timedelta(minutes=TF)) > MAX_AGE:
                    continue
                state = f"3M|{symbol}|{t.isoformat()}|{side}"
                if state in sent:
                    continue
                ok, why = passes(d.iloc[i], side)
                if not ok:
                    continue
                opt = o.pick_mcx(rows, commodity, side) if commodity else o.pick_option(key, side)
                if opt and (opt["volume"] < MIN_OPTION_VOLUME or opt["ltp"] < MIN_PREMIUM):
                    continue
                ourl = option_url(symbol, opt, side)
                mid = tg(o.message(name, side, opt, d.iloc[:i + 1]), symbol=symbol, opt_url=ourl) if opt else None
                if mid:
                    sent.add(state)
                    if opt.get("ikey"):
                        tps, sl = levels(opt, side, d.iloc[i])
                        end = datetime.now(s.IST).replace(hour=15, minute=30) if not commodity \
                            else datetime.now(s.IST).replace(hour=23, minute=55)
                        open_trades.append({"name": name, "ikey": opt["ikey"], "entry": opt["ltp"],
                                            "label": f"{opt['strike']:g} {'CE' if side == 'BUY' else 'PE'}",
                                            "tps": tps, "sl": sl, "hit": 0, "until": end,
                                            "msg": mid, "symbol": symbol, "opt_url": ourl})
                    count += 1
                    time.sleep(1.1)
        except PermissionError:
            raise
        except Exception as e:
            print(name, "error:", e)
    try:
        track_hits()
    except PermissionError:
        raise
    except Exception as e:
        print("hit-check error:", e)
    print(f"{now:%H:%M} alerts: {count} | नज़र में: {len(open_trades)}", flush=True)

def main():
    if not o.TOKEN:
        raise SystemExit("UPSTOX_ANALYTICS_TOKEN नहीं मिला")
    if datetime.now(s.IST).hour < 8:    # रात में देर से शुरू हुआ run तुरंत बंद
        return
    s.TIMEFRAME = f"{TF}m"
    start, sent = datetime.now(s.IST), set()
    items, rows = watch_list()
    print("Symbols:", len(items), flush=True)
    while True:
        try:
            scan(items, rows, sent)
        except PermissionError as e:
            s.send(f"⚠️ {e}")
            raise SystemExit(1)
        now = datetime.now(s.IST)
        if now.date() != start.date() or now.weekday() >= 5 or now - start > RUN_FOR \
                or now.hour * 60 + now.minute > 23 * 60 + 50:
            break
        time.sleep(TF * 60 - (now.minute % TF * 60 + now.second) + 8)

if __name__ == "__main__":
    main()
