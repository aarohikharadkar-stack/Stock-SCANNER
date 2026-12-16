import os
import json
import requests
import pandas as pd
import yfinance as yf

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]

SYMBOLS = {
    "Gold": "GC=F",
    "Natural Gas": "NG=F",
    "Crude Oil": "CL=F",
}

EMA_FAST = 5
EMA_SLOW = 13
ATR_LEN = 14
SL_ATR_MULT = 1.5
RR1, RR2, RR3 = 1.0, 2.0, 3.0
INTERVAL = "5m"
DISPLAY_TZ = "Asia/Kolkata"
STATE_FILE = "state.json"


def send(msg):
    try:
        requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            data={"chat_id": CHAT_ID, "text": msg, "parse_mode": "HTML"},
            timeout=15,
        )
    except Exception as e:
        print("Telegram error:", e)


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as f:
            return json.load(f)
    return {"last_ts": {}, "trades": {}}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


def get_data(ticker):
    df = yf.Ticker(ticker).history(period="5d", interval=INTERVAL)
    df = df[["Open", "High", "Low", "Close"]].dropna()
    if len(df) and pd.Timestamp.now(tz=df.index.tz) < df.index[-1] + pd.Timedelta(minutes=5):
        df = df.iloc[:-1]
    return df


def add_indicators(df):
    df["fast"] = df["Close"].ewm(span=EMA_FAST, adjust=False).mean()
    df["slow"] = df["Close"].ewm(span=EMA_SLOW, adjust=False).mean()
    prev_close = df["Close"].shift(1)
    tr = pd.concat(
        [df["High"] - df["Low"],
         (df["High"] - prev_close).abs(),
         (df["Low"] - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    df["atr"] = tr.ewm(alpha=1 / ATR_LEN, adjust=False).mean()
    df["buy"] = (df["fast"] > df["slow"]) & (df["fast"].shift(1) <= df["slow"].shift(1))
    df["sell"] = (df["fast"] < df["slow"]) & (df["fast"].shift(1) >= df["slow"].shift(1))
    return df


def fmt(x):
    return f"{x:.3f}"


def local_time(ts):
    return ts.tz_convert(DISPLAY_TZ).strftime("%d-%b %H:%M")


def make_table(t):
    rows = [
        ("Entry", fmt(t["entry"])),
        ("SL", fmt(t["sl"])),
        ("TP1", fmt(t["tp1"])),
        ("TP2", fmt(t["tp2"])),
        ("TP3", fmt(t["tp3"])),
    ]
    w1 = max(len(r[0]) for r in rows)
    w2 = max(len(r[1]) for r in rows)
    top = "┌" + "─" * (w1 + 2) + "┬" + "─" * (w2 + 2) + "┐"
    bot = "└" + "─" * (w1 + 2) + "┴" + "─" * (w2 + 2) + "┘"
    lines = [top]
    for label, val in rows:
        lines.append("│ " + label.ljust(w1) + " │ " + val.rjust(w2) + " │")
    lines.append(bot)
    return "<pre>" + "\n".join(lines) + "</pre>"


def check_hits(state, name, ticker, row, ts):
    t = state["trades"].get(name)
    if not t:
        return
    d = t["dir"]
    high, low = row["High"], row["Low"]

    sl_hit = (low <= t["sl"]) if d == 1 else (high >= t["sl"])
    if sl_hit:
        send(f"❌ <b>SL HIT</b> — {name} ({ticker})\nSL: {fmt(t['sl'])}\n🕒 {local_time(ts)}")
        state["trades"][name] = None
        return

    for i, key in enumerate(["tp1", "tp2", "tp3"], start=1):
        hit = (high >= t[key]) if d == 1 else (low <= t[key])
        if hit and not t["hit"][i - 1]:
            t["hit"][i - 1] = True
            send(f"✅ <b>TP{i} HIT</b> — {name} ({ticker})\nTP{i}: {fmt(t[key])}\n🕒 {local_time(ts)}")

    if t["hit"][2]:
        state["trades"][name] = None


def new_trade(state, name, ticker, row, ts, direction):
    risk = float(row["atr"]) * SL_ATR_MULT
    entry = float(row["Close"])
    t = {
        "dir": direction,
        "entry": entry,
        "sl": entry - direction * risk,
        "tp1": entry + direction * risk * RR1,
        "tp2": entry + direction * risk * RR2,
        "tp3": entry + direction * risk * RR3,
        "hit": [False, False, False],
    }
    state["trades"][name] = t
    head = "🟢 <b>BUY SIGNAL</b>" if direction == 1 else "🔴 <b>SELL SIGNAL</b>"
    send(
        f"{head}\n"
        f"<b>{name}</b> ({ticker}) | 5m\n\n"
        f"{make_table(t)}\n"
        f"🕒 {local_time(ts)}"
    )


def process(state, name, ticker):
    df = add_indicators(get_data(ticker))
    if df.empty:
        return
    last = state["last_ts"].get(name)
    if last is None:
        state["last_ts"][name] = df.index[-1].isoformat()
        return
    fresh = df[df.index > pd.Timestamp(last)]
    for ts, row in fresh.iterrows():
        check_hits(state, name, ticker, row, ts)
        if row["buy"]:
            new_trade(state, name, ticker, row, ts, 1)
        elif row["sell"]:
            new_trade(state, name, ticker, row, ts, -1)
        state["last_ts"][name] = ts.isoformat()


def main():
    state = load_state()
    for name, ticker in SYMBOLS.items():
        try:
            process(state, name, ticker)
        except Exception as e:
            print(name, "error:", e)
    save_state(state)


if __name__ == "__main__":
    main()
