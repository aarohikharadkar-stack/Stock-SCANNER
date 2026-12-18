import math
import sys
from dataclasses import dataclass

import numpy as np
import pandas as pd

# ------------------------- सेटिंग्स (यहाँ बदलें) -------------------------
SYMBOLS = [
    "RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "INFY",
    "SBIN", "AXISBANK", "ITC", "LT", "BHARTIARTL",
    "TATAMOTORS", "MARUTI", "BAJFINANCE", "KOTAKBANK", "HINDUNILVR",
]
CAPITAL = 50_000          # कुल पूंजी (₹)
RISK_PER_TRADE = 0.01     # हर ट्रेड में पूंजी का 1% रिस्क
LEVERAGE = 5              # इंट्राडे मार्जिन (1 = कोई लीवरेज नहीं)
RR = 2.0                  # रिस्क:रिवॉर्ड = 1:2
MAX_TRADES_PER_DAY = 3    # दिन में कुल अधिकतम ट्रेड
DAILY_LOSS_LIMIT = 0.02   # दिन का नुकसान 2% पहुँचे तो उस दिन बंद
COST_PCT = 0.0006         # ब्रोकरेज+STT+चार्जेस+स्लिपेज का अनुमान
MIN_RANGE_PCT = 0.003     # रेंज 0.3% से कम हो तो ट्रेड छोड़ें
MAX_RANGE_PCT = 0.02      # रेंज 2% से ज़्यादा हो तो छोड़ें
OR_START, OR_END = "09:15", "09:30"
EXIT_TIME = "15:15"
# -----------------------------------------------------------------------


@dataclass
class Trade:
    date: object
    symbol: str
    side: str
    entry: float
    stop: float
    target: float
    exit_price: float
    exit_reason: str
    qty: int
    gross: float
    cost: float
    net: float


def load_yfinance(symbol: str) -> pd.DataFrame:
    import yfinance as yf

    df = yf.download(
        f"{symbol}.NS", period="60d", interval="5m",
        auto_adjust=False, progress=False,
    )
    if df is None or df.empty:
        return pd.DataFrame()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df[["Open", "High", "Low", "Close", "Volume"]].dropna()
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    df.index = df.index.tz_convert("Asia/Kolkata")
    return df


def load_csv(path: str) -> pd.DataFrame:
    """CSV में कॉलम चाहिए: datetime, open, high, low, close, volume (5 मिनट की कैंडल)"""
    df = pd.read_csv(path, parse_dates=["datetime"]).set_index("datetime")
    df.columns = [c.capitalize() for c in df.columns]
    if df.index.tz is None:
        df.index = df.index.tz_localize("Asia/Kolkata")
    return df


def simulate_day(day_df: pd.DataFrame, symbol: str) -> Trade | None:
    """एक स्टॉक के एक दिन का ORB ट्रेड (अगर बना) लौटाता है।"""
    opening = day_df.between_time(OR_START, "09:29")
    rest = day_df.between_time(OR_END, EXIT_TIME)
    if len(opening) < 3 or len(rest) < 3:
        return None

    or_high, or_low = opening["High"].max(), opening["Low"].min()
    mid = (or_high + or_low) / 2
    range_pct = (or_high - or_low) / mid
    if range_pct < MIN_RANGE_PCT or range_pct > MAX_RANGE_PCT:
        return None

    rows = rest.reset_index()
    ts_col = rows.columns[0]

    for i in range(len(rows) - 1):
        close = rows.loc[i, "Close"]
        side = None
        if close > or_high:
            side = "BUY"
        elif close < or_low:
            side = "SELL"
        if side is None:
            continue

        entry = rows.loc[i + 1, "Open"]
        stop = or_low if side == "BUY" else or_high
        risk = abs(entry - stop)
        if risk <= 0 or risk / entry > MAX_RANGE_PCT:
            return None
        target = entry + RR * risk if side == "BUY" else entry - RR * risk

        risk_amount = CAPITAL * RISK_PER_TRADE
        qty = math.floor(risk_amount / risk)
        qty = min(qty, math.floor(CAPITAL * LEVERAGE / entry))
        if qty < 1:
            return None

        exit_price, reason = None, None
        for j in range(i + 1, len(rows)):
            hi, lo = rows.loc[j, "High"], rows.loc[j, "Low"]
            if side == "BUY":
                hit_sl, hit_tp = lo <= stop, hi >= target
            else:
                hit_sl, hit_tp = hi >= stop, lo <= target
            if hit_sl:
                exit_price, reason = stop, "STOP"
                break
            if hit_tp:
                exit_price, reason = target, "TARGET"
                break
        if exit_price is None:
            exit_price, reason = rows.loc[len(rows) - 1, "Close"], "EOD"

        direction = 1 if side == "BUY" else -1
        gross = (exit_price - entry) * direction * qty
        cost = (entry + exit_price) * qty * COST_PCT / 2
        return Trade(
            date=rows.loc[i, ts_col].date(), symbol=symbol, side=side,
            entry=round(entry, 2), stop=round(stop, 2), target=round(target, 2),
            exit_price=round(exit_price, 2), exit_reason=reason, qty=qty,
            gross=round(gross, 2), cost=round(cost, 2), net=round(gross - cost, 2),
        )
    return None


def run_backtest(data: dict[str, pd.DataFrame]) -> pd.DataFrame:
    all_trades: list[Trade] = []
    days = sorted({d for df in data.values() for d in df.index.date})

    for day in days:
        day_trades: list[Trade] = []
        for sym, df in data.items():
            day_df = df[df.index.date == day]
            if day_df.empty:
                continue
            t = simulate_day(day_df, sym)
            if t:
                day_trades.append(t)

        day_trades = day_trades[:MAX_TRADES_PER_DAY]

        pnl_so_far = 0.0
        for t in day_trades:
            if pnl_so_far <= -CAPITAL * DAILY_LOSS_LIMIT:
                break
            all_trades.append(t)
            pnl_so_far += t.net

    return pd.DataFrame([t.__dict__ for t in all_trades])


def report(trades: pd.DataFrame) -> None:
    if trades.empty:
        print("कोई ट्रेड नहीं बना। सेटिंग्स या डेटा जाँचें।")
        return

    daily = trades.groupby("date")["net"].sum()
    equity = daily.cumsum()
    drawdown = (equity - equity.cummax()).min()
    wins = trades[trades["net"] > 0]
    losses = trades[trades["net"] <= 0]
    gross_win, gross_loss = wins["net"].sum(), abs(losses["net"].sum())
    pf = gross_win / gross_loss if gross_loss else float("inf")

    print("=" * 52)
    print("ORB बैकटेस्ट रिज़ल्ट")
    print("=" * 52)
    print(f"ट्रेडिंग दिन              : {len(daily)}")
    print(f"कुल ट्रेड                 : {len(trades)}")
    print(f"Win rate                  : {len(wins) / len(trades) * 100:.1f}%")
    print(f"नेट P&L (खर्चे के बाद)    : ₹{trades['net'].sum():,.0f}")
    print(f"खर्चे (कुल)               : ₹{trades['cost'].sum():,.0f}")
    print(f"औसत रोज़ का P&L           : ₹{daily.mean():,.0f}")
    print(f"सबसे अच्छा / बुरा दिन     : ₹{daily.max():,.0f} / ₹{daily.min():,.0f}")
    print(f"Profit factor             : {pf:.2f}   (1 से ऊपर = प्रॉफिट)")
    print(f"Max drawdown              : ₹{drawdown:,.0f}")
    print(f"प्रॉफिट वाले दिन          : {(daily > 0).mean() * 100:.0f}%")
    print("-" * 52)
    print("एग्ज़िट कैसे हुए:")
    print(trades["exit_reason"].value_counts().to_string())
    print("-" * 52)
    print("स्टॉक-वार नेट P&L:")
    print(trades.groupby("symbol")["net"].sum().sort_values().round(0).to_string())
    print("=" * 52)
    print("ध्यान: छोटा सैंपल (~60 दिन) है। इसे पक्का सबूत न मानें।")


def main() -> None:
    data: dict[str, pd.DataFrame] = {}
    for sym in SYMBOLS:
        try:
            df = load_yfinance(sym)
        except Exception as e:
            print(f"{sym}: डेटा नहीं मिला ({e})")
            continue
        if df.empty:
            print(f"{sym}: खाली डेटा, छोड़ रहे हैं")
            continue
        data[sym] = df
        print(f"{sym}: {len(df)} कैंडल लोड हुईं")

    if not data:
        sys.exit("कोई डेटा लोड नहीं हुआ। इंटरनेट/yfinance जाँचें।")

    trades = run_backtest(data)
    trades.to_csv("orb_trades.csv", index=False)
    report(trades)
    print("\nसारे ट्रेड orb_trades.csv में सेव हो गए।")


if __name__ == "__main__":
    main()
