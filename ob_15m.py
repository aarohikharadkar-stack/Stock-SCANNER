from datetime import datetime, timedelta
from urllib.parse import quote

import ob_1h as m

m.STATE_FILE = "ob15_state.json"
m.TRADES_FILE = "ob15_trades.csv"
old_send = m.send


def send(text, name=None, reply=None):
    text = text.replace("1 घंटे", "15 मिनट").replace("TF: 1h", "TF: 15m")
    return old_send("⏱️ 15 MIN\n" + text, name, reply)


def candles(key, token, now):
    k = quote(key, safe="")
    today = now.date()
    rows = m.get(f"{m.BASE}/{k}/minutes/15/{today}/{today - timedelta(days=28)}", token)
    rows += m.get(f"{m.BASE}/intraday/{k}/minutes/15", token)
    out = {}
    for c in rows:
        t = datetime.fromisoformat(c[0]).astimezone(m.IST)
        end = min(t + timedelta(minutes=15), m.at(t.date(), m.closing(key)))
        if end <= now:
            out[t] = {"t": t, "o": c[1], "h": c[2], "l": c[3], "c": c[4], "v": c[5]}
    return [out[t] for t in sorted(out)]


m.send = send
m.hourly = candles
m.main()
