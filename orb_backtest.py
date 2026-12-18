import json
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import requests

IST = ZoneInfo("Asia/Kolkata")

SYMBOLS = [
    "RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "INFY",
    "SBIN", "AXISBANK", "ITC", "LT", "BHARTIARTL",
    "TATAMOTORS", "MARUTI", "BAJFINANCE", "KOTAKBANK", "HINDUNILVR",
    "SUNPHARMA", "TITAN", "ADANIENT", "WIPRO", "HCLTECH",
]
STRATEGY_NAME = "ORB Backtest"
TARGET_R = (1, 2, 3)
MIN_RANGE_PCT = 0.003
MAX_RANGE_PCT = 0.02
ALERT_UNTIL = "11:30"
LOOKBACK_MIN = 20
VOL_MULT = 1.5
PERFECT_SCORE = 8
STATE_FILE = "sent_alerts.json"


def fetch(symbol: str) -> pd.DataFrame:
    import yfinance as yf

    df = yf.download(
        f"{symbol}.NS", period="5d", interval="5m",
        auto_adjust=False, progress=False,
    )
    if df is None or df.empty:
        return pd.DataFrame()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df[["Open", "High", "Low", "Close", "Volume"]].dropna()
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    df.index = df.index.tz_convert(IST)
    return df


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, 1e-9))


def money(x: float) -> str:
    return f"₹{x:,.2f}"


def analyze(symbol: str, df: pd.DataFrame, now: datetime) -> dict | None:
    if df.empty:
        return None
    df = df[df.index + pd.Timedelta(minutes=5) <= now]
    today = now.date()
    df_today = df[df.index.date == today]
    prev = df[df.index.date < today]
    if df_today.empty or prev.empty:
        return None

    opening = df_today.between_time("09:15", "09:29")
    if len(opening) < 3:
        return None
    or_high, or_low = opening["High"].max(), opening["Low"].min()
    mid = (or_high + or_low) / 2
    rng_pct = (or_high - or_low) / mid
    if rng_pct < MIN_RANGE_PCT or rng_pct > MAX_RANGE_PCT:
        return None

    after = df_today.between_time("09:30", "15:15")
    side, ts = None, None
    for t, row in after.iterrows():
        if row["Close"] > or_high:
            side, ts = "BUY", t
            break
        if row["Close"] < or_low:
            side, ts = "SELL", t
            break
    if side is None:
        return None

    close_time = ts + pd.Timedelta(minutes=5)
    age_min = (now - close_time).total_seconds() / 60
    if age_min > LOOKBACK_MIN or close_time.strftime("%H:%M") > ALERT_UNTIL:
        return None

    price = float(after.loc[ts, "Close"])
    stop = float(or_low if side == "BUY" else or_high)
    risk = abs(price - stop)
    if risk <= 0 or risk / price > MAX_RANGE_PCT:
        return None
    sign = 1 if side == "BUY" else -1
    targets = [price + sign * r * risk for r in TARGET_R]

    full = df[df.index <= ts]
    ema9 = float(full["Close"].ewm(span=9, adjust=False).mean().iloc[-1])
    ema21 = float(full["Close"].ewm(span=21, adjust=False).mean().iloc[-1])
    rsi14 = float(rsi(full["Close"]).iloc[-1])
    td = df_today[df_today.index <= ts]
    tp = (td["High"] + td["Low"] + td["Close"]) / 3
    vwap = float((tp * td["Volume"]).sum() / max(td["Volume"].sum(), 1))
    vol = float(after.loc[ts, "Volume"])
    avg_vol = float(full["Volume"].iloc[-21:-1].mean())
    vol_ratio = vol / avg_vol if avg_vol > 0 else 0.0
    prev_close = float(prev["Close"].iloc[-1])

    if side == "BUY":
        vol_ok = vol_ratio >= VOL_MULT
        vwap_ok = price > vwap
        ema_ok = ema9 > ema21
        rsi_ok = 55 <= rsi14 <= 75
        prev_ok = price > prev_close
    else:
        vol_ok = vol_ratio >= VOL_MULT
        vwap_ok = price < vwap
        ema_ok = ema9 < ema21
        rsi_ok = 25 <= rsi14 <= 45
        prev_ok = price < prev_close

    checks = [
        (vol_ok, "Volume", f"{vol_ratio:.1f}x औसत ({vol:,.0f})"),
        (vwap_ok, "VWAP", money(vwap)),
        (ema_ok, "EMA 9 / 21", f"{ema9:,.2f} / {ema21:,.2f}"),
        (rsi_ok, "RSI (14)", f"{rsi14:.1f}"),
        (prev_ok, "पिछला क्लोज़", money(prev_close)),
    ]
    score = 2 * sum(1 for ok, _, _ in checks if ok)

    return dict(
        symbol=symbol, side=side, price=price, stop=stop, targets=targets,
        or_high=float(or_high), or_low=float(or_low), checks=checks,
        score=score, time=close_time.strftime("%H:%M"),
    )


def build_message(a: dict) -> str:
    buy = a["side"] == "BUY"
    dot = "🟢" if buy else "🔴"
    head = f"{dot}{dot} <b>{a['side']} SIGNAL</b> {dot}{dot}"
    lines = [
        head,
        f"📊 <b>{STRATEGY_NAME}</b> • {a['time']}",
        "━━━━━━━━━━━━━━",
        f"<b>{a['symbol']}</b>",
        f"💰 प्राइस: <b>{money(a['price'])}</b>",
        f"🛑 स्टॉप-लॉस: {money(a['stop'])}",
        f"🎯 Target 1: {money(a['targets'][0])}",
        f"🎯 Target 2: {money(a['targets'][1])}",
        f"🎯 Target 3: {money(a['targets'][2])}",
        "━━━━━━━━━━━━━━",
        f"📐 Opening Range: {a['or_low']:,.2f} - {a['or_high']:,.2f}",
    ]
    for ok, name, val in a["checks"]:
        lines.append(f"{'✅' if ok else '❌'} {name}: {val}")
    lines.append("━━━━━━━━━━━━━━")
    lines.append(f"⭐ स्कोर: <b>{a['score']}/10</b>")
    if a["score"] >= PERFECT_SCORE:
        lines.append(f"✅ <b>परफेक्ट {a['side']}</b> (सारे संकेत साथ हैं)")
    elif a["score"] >= 6:
        lines.append(f"⚠️ {a['side']} लिया जा सकता है, पर सावधानी से (कुछ संकेत कमज़ोर)")
    else:
        lines.append(f"❌ कमज़ोर सिग्नल, {a['side']} न लेना ही बेहतर")
    lines.append("<i>यह सिर्फ़ सिग्नल है, गारंटी नहीं। स्टॉप-लॉस ज़रूर लगाएं।</i>")
    return "\n".join(lines)


def send_telegram(text: str) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN") or os.environ.get("TELEGRAM_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        print("[टेस्ट मोड: टोकन नहीं मिला]\n" + text + "\n")
        return
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data={"chat_id": chat_id, "text": text, "parse_mode": "HTML"},
        timeout=30,
    )
    if not r.ok:
        print("Telegram error:", r.status_code, r.text)


def load_state(today: str) -> dict:
    try:
        with open(STATE_FILE) as f:
            state = json.load(f)
    except Exception:
        state = {}
    return {k: v for k, v in state.items() if k.startswith(today)}


def main() -> None:
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        send_telegram("✅ ORB Alert टेस्ट: Telegram कनेक्शन ठीक है")
    fake = os.environ.get("ORB_NOW")
    now = datetime.fromisoformat(fake).astimezone(IST) if fake else datetime.now(IST)
    if now.weekday() >= 5:
        print("वीकेंड, कोई काम नहीं।")
        return

    today = now.strftime("%Y-%m-%d")
    state = load_state(today)

    for sym in SYMBOLS:
        try:
            df = fetch(sym)
            a = analyze(sym, df, now)
        except Exception as e:
            print(f"{sym}: एरर ({e})")
            continue
        if not a:
            continue
        key = f"{today}|{sym}"
        if key in state:
            continue
        send_telegram(build_message(a))
        state[key] = a["side"]
        print(f"{sym}: {a['side']} अलर्ट भेजा, स्कोर {a['score']}")

    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


if __name__ == "__main__":
    sys.exit(main())
