import csv
import html
import json
import os
import re
from datetime import datetime, timedelta
from urllib.parse import quote

import requests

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


# ---------- टेबल रिपोर्ट ----------

def send_table(title, blocks):
    """टेबल को सीधे कॉलम वाले (monospace) अक्षरों में भेजो, लंबी हो तो कई मैसेज में।"""
    found = re.search(r"\d+:[A-Za-z0-9_-]{30,}", os.environ.get("TELEGRAM_TOKEN", ""))
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip().strip("\"'")
    if not found or not chat:
        raise RuntimeError("TELEGRAM_TOKEN या TELEGRAM_CHAT_ID गलत है")
    parts = [""]
    for b in blocks:
        if len(parts[-1]) + len(b) > 3000:
            parts.append("")
        parts[-1] += b + "\n"
    for part in parts:
        r = requests.post(
            f"https://api.telegram.org/bot{found.group()}/sendMessage",
            data={"chat_id": chat, "parse_mode": "HTML",
                  "text": f"⏱️ 15 MIN\n{title}\n<pre>{html.escape(part)}</pre>"},
            timeout=30)
        if not r.ok:
            raise RuntimeError(f"Telegram error {r.status_code}")


def short(name):
    """'NIFTY 23500 CE 2027-01-07|KN Smart' -> 'NIFTY 23500 CE'"""
    return " ".join(name.split("|")[0].split()[:3])


def source(name):
    return name.partition("|")[2]


def open_blocks(trades):
    blocks = []
    for i, (name, p) in enumerate(trades.items(), 1):
        lines = [f"{i}) {short(name)} {p['side']}",
                 f"   {source(name)}",
                 f"Entry {p['entry']:>10.2f}",
                 f"SL    {p['sl']:>10.2f}"]
        for n, t in enumerate(p["targets"]):
            lines.append(f"T{n + 1}    {t:>10.2f}" + (" ✓" if n < p.get("hit", 0) else ""))
        blocks.append("\n".join(lines) + "\n")
    return blocks


def closed_today(day):
    if not os.path.exists(m.TRADES_FILE):
        return []
    with open(m.TRADES_FILE, newline="") as f:
        return [r for r in csv.DictReader(f) if r["date"] == day]


def result_blocks(closed, trades):
    """हर ट्रेड का SL / T1 / T2 / T3, और नीचे कुल जोड़।"""
    rows = [(r["name"], float(r["entry"]), r["reason"] == "SL",
             int(r["targets_hit"]), "बंद") for r in closed]
    rows += [(n, p["entry"], False, p.get("hit", 0), "OPEN") for n, p in trades.items()]
    blocks = []
    for i, (name, entry, sl, hit, status) in enumerate(rows, 1):
        marks = " ".join("✓" if hit >= n else "-" for n in (1, 2, 3))
        blocks.append(f"{i}) {short(name)} [{status}]\n"
                      f"   {source(name)}\n"
                      f"Entry {entry:.2f}\n"
                      f"SL {'✗' if sl else '-'} | T1 T2 T3: {marks}\n")
    total = [f"कुल ट्रेड : {len(rows)}",
             f"बंद       : {len(closed)}",
             f"खुले      : {len(trades)}",
             f"SL हिट    : {sum(r[2] for r in rows)}"]
    total += [f"T{n} हिट    : {sum(r[3] >= n for r in rows)}" for n in (1, 2, 3)]
    blocks.append("\n".join(total))
    return blocks


def report():
    now = datetime.now(m.IST)
    if now.weekday() >= 5 or now.hour < 9 or not os.path.exists(m.STATE_FILE):
        return
    with open(m.STATE_FILE) as f:
        state = json.load(f)
    day = str(now.date())
    sent = state.get("report", {})
    if sent.get("day") != day:
        sent = {"day": day, "slot": "", "closed": 0, "final": []}
    trades = state.get("open", {})
    closed = closed_today(day)
    clock = now.strftime("%H:%M")
    slot = f"{now.hour}:{now.minute // 30 * 30:02d}"

    def save():
        state["report"] = sent
        with open(m.STATE_FILE, "w") as f:
            json.dump(state, f)

    # हर आधे घंटे में चालू ट्रेड
    if trades and sent["slot"] != slot:
        send_table(f"📋 चालू ट्रेड - {clock}", open_blocks(trades))
        sent["slot"] = slot
        save()
    # कोई ट्रेड बंद हुआ तो रिज़ल्ट टेबल
    if len(closed) > sent["closed"]:
        send_table(f"🎯 आज के बंद ट्रेड - {clock}", result_blocks(closed, {}))
        sent["closed"] = len(closed)
        save()
    # दिन की रिपोर्ट: 3:35 के बाद और रात 11:30 के बाद
    for mark in ("15:35", "23:30"):
        if clock >= mark and mark not in sent["final"] and (closed or trades):
            send_table(f"📊 दिन की रिपोर्ट {day} - {clock}", result_blocks(closed, trades))
            sent["final"].append(mark)
            save()


m.send = send
m.hourly = candles
try:
    m.main()
finally:
    try:
        report()
    except Exception as e:
        print("रिपोर्ट नहीं भेजी जा सकी:", type(e).__name__, e if isinstance(e, RuntimeError) else "")
