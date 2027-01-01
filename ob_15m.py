import csv
import io
import json
import os
import re
import subprocess
import sys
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


# ---------- इमेज रिपोर्ट ----------

NAVY, WHITE, GRID = (22, 40, 70), (255, 255, 255), (180, 190, 210)
RED, GREEN, BLUE = (205, 40, 40), (30, 145, 70), (55, 95, 165)
LIGHT_RED, LIGHT_GREEN = (252, 220, 220), (214, 242, 222)
DEJAVU = "/usr/share/fonts/truetype/dejavu/DejaVuSans{}.ttf"
NOTO = "/usr/share/fonts/truetype/noto/NotoSansDevanagari-{}.ttf"
WIDTHS = [330, 190, 190, 190, 190, 190, 260, 420]  # कॉलम की चौड़ाई
HEADS = [("स्टॉक", "STOCK"), ("बाय प्राइस", "BUY"), ("स्टॉप लॉस", "STOP LOSS"),
         ("टारगेट 1", "TARGET 1"), ("टारगेट 2", "TARGET 2"), ("टारगेट 3", "TARGET 3"),
         ("सॉफ्टवेयर", "SOFTWARE"), ("स्टेटस", "STATUS")]


def prepare():
    """Pillow और हिंदी फ़ॉन्ट न हों तो लगा लो (GitHub Actions पर)।"""
    try:
        import PIL  # noqa
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "pillow"], check=True, timeout=180)
    if not os.path.exists(NOTO.format("Bold")):
        try:
            subprocess.run("sudo apt-get update -qq; sudo apt-get install -y -qq "
                           "fonts-noto-core fonts-dejavu-core libfribidi0",
                           shell=True, timeout=300, capture_output=True)
        except Exception:
            pass


def draw_image(rows, day, clock):
    from PIL import Image, ImageDraw, ImageFont, features
    hindi_ok = os.path.exists(NOTO.format("Bold")) and features.check("raqm")

    def font(text, size, bold):
        if re.search("[\u0900-\u097f]", text):
            return ImageFont.truetype(NOTO.format("Bold" if bold else "Regular"), size)
        return ImageFont.truetype(DEJAVU.format("-Bold" if bold else ""), size)

    def write(x, y, text, size, color, bold=False, width=None):
        """हिंदी और अंग्रेज़ी/अंक अलग फ़ॉन्ट से, बीच में (center)।"""
        runs = re.findall("[\u0900-\u097f]+(?: [\u0900-\u097f]+)*|[^\u0900-\u097f]+", text)
        while True:
            fonts = [font(r, size, bold) for r in runs]
            total = sum(d.textlength(r, font=f) for r, f in zip(runs, fonts))
            if not width or total <= width - 16 or size <= 16:
                break
            size -= 2
        if width:
            x += (width - total) / 2
        for r, f in zip(runs, fonts):
            d.text((x, y), r, font=f, fill=color, anchor="ls")
            x += d.textlength(r, font=f)

    def t(hi, en):
        return hi if hindi_ok else en

    total_w = sum(WIDTHS) + 80
    height = 300 + 120 + 90 * len(rows) + 190
    img = Image.new("RGB", (total_w, height), (244, 246, 250))
    d = ImageDraw.Draw(img)

    # ऊपर का बैनर: नीले से नारंगी रंग
    for x in range(40, total_w - 40):
        k = max(0, (x / total_w - 0.4) / 0.6)
        d.line([(x, 30), (x, 260)], fill=tuple(int(a + (b - a) * k) for a, b in zip(NAVY, (240, 110, 30))))
    # ऊपर जाता तीर
    d.line([(1700, 225), (1790, 140), (1840, 180), (1945, 80)], fill=(70, 200, 90), width=18)
    d.polygon([(1975, 55), (1900, 70), (1960, 128)], fill=(70, 200, 90))

    write(100, 145, t("15 मिनट चार्ट पे आज के सिग्नल", "TODAY'S SIGNALS ON 15 MIN CHART"), 70, WHITE, True)
    write(100, 220, f"{day}  |  {clock}", 34, WHITE, True)

    y = 290
    x = 40
    for w, (hi, en) in zip(WIDTHS, HEADS):
        d.rectangle([x, y, x + w, y + 120], fill=NAVY, outline=GRID, width=2)
        write(x, y + 58, t(hi, en), 36, WHITE, True, w)
        write(x, y + 98, en, 22, (180, 195, 220), False, w)
        x += w
    y += 120

    for i, r in enumerate(rows):
        hit, stopped = r["hit"], r["sl_hit"]
        if stopped:
            status, badge = t("स्टॉप लॉस हिट", "STOP LOSS HIT"), RED
            if hit:
                status = t(f"टारगेट {hit} के बाद SL हिट", f"T{hit} THEN SL HIT")
        elif hit:
            status, badge = t(f"टारगेट {hit} हिट", f"TARGET {hit} HIT"), GREEN
        else:
            status, badge = t("बाइंग चालू है", "RUNNING"), BLUE
        values = [r["name"], r["entry"], r["sl"], *r["targets"], r["source"], status]
        x = 40
        for col, (w, v) in enumerate(zip(WIDTHS, values)):
            fill = WHITE if i % 2 == 0 else (236, 240, 247)
            color, bold = (25, 25, 35), col == 0
            if col == 2 and stopped:
                fill, color, bold = LIGHT_RED, RED, True
            if col in (3, 4, 5) and hit >= col - 2:
                fill, color, bold = LIGHT_GREEN, GREEN, True
            d.rectangle([x, y, x + w, y + 90], fill=fill, outline=GRID, width=2)
            if col == 7:
                d.rounded_rectangle([x + 12, y + 14, x + w - 12, y + 76], 12, fill=badge)
                color, bold = WHITE, True
            text = v if isinstance(v, str) else f"{v:,.2f}"
            write(x, y + 57, text, 32, color, bold, w)
            x += w
        y += 90

    counts = [sum(r["sl_hit"] for r in rows)] + [sum(r["hit"] >= n for r in rows) for n in (1, 2, 3)]
    d.rectangle([40, y + 20, total_w - 40, y + 90], fill=NAVY)
    write(40, y + 68, f"TOTAL: {len(rows)}   |   SL HIT: {counts[0]}   |   T1: {counts[1]}   |   "
          f"T2: {counts[2]}   |   T3: {counts[3]}", 34, WHITE, True, total_w - 80)
    write(40, y + 145, t("नोट: केवल शैक्षणिक उद्देश्यों के लिए (पेपर ट्रेडिंग)",
                         "For educational purposes only (paper trading)"), 28, NAVY, False, total_w - 80)
    return img


def send_images(rows, clock, day, caption):
    found = re.search(r"\d+:[A-Za-z0-9_-]{30,}", os.environ.get("TELEGRAM_TOKEN", ""))
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip().strip("\"'")
    if not found or not chat:
        raise RuntimeError("TELEGRAM_TOKEN या TELEGRAM_CHAT_ID गलत है")
    prepare()
    for start in range(0, len(rows), 15):  # एक इमेज में 15 ट्रेड
        buf = io.BytesIO()
        draw_image(rows[start:start + 15], day, clock).save(buf, "PNG")
        r = requests.post(f"https://api.telegram.org/bot{found.group()}/sendPhoto",
                          data={"chat_id": chat, "caption": caption},
                          files={"photo": ("report.png", buf.getvalue(), "image/png")},
                          timeout=60)
        if not r.ok:
            raise RuntimeError(f"Telegram error {r.status_code}")


def load_state():
    if not os.path.exists(m.STATE_FILE):
        return {}
    with open(m.STATE_FILE) as f:
        return json.load(f)


def closed_today(day):
    if not os.path.exists(m.TRADES_FILE):
        return []
    with open(m.TRADES_FILE, newline="") as f:
        return [r for r in csv.DictReader(f) if r["date"] == day]


def row(name, p, entry, hit, sl_hit):
    label, _, source = name.partition("|")
    title = " ".join(label.split()[:3])
    if p.get("side") == "SELL":
        title += " (SELL)"
    return {"name": title, "entry": entry, "sl": p.get("sl", "-"),
            "targets": p.get("targets", ["-", "-", "-"]), "source": source or "-",
            "hit": hit, "sl_hit": sl_hit}


def report(before):
    """before = स्कैन से पहले की state, ताकि बंद हुए ट्रेड का SL/टारगेट याद रहे।"""
    now = datetime.now(m.IST)
    if now.weekday() >= 5 or now.hour < 9:
        return
    state = load_state()
    day = str(now.date())
    sent = before.get("report") or state.get("report") or {}
    if sent.get("day") != day:
        sent = {"day": day, "slot": "", "closed": 0, "final": [], "book": {}}
    book = sent.setdefault("book", {})
    trades = state.get("open", {})
    for source in (before.get("open", {}), trades):
        for name, p in source.items():
            book[name] = {k: p[k] for k in ("side", "entry", "sl", "targets")}
    closed = closed_today(day)

    def save():
        state["report"] = sent
        with open(m.STATE_FILE, "w") as f:
            json.dump(state, f)

    save()
    rows = [row(r["name"], book.get(r["name"], {"side": r["side"]}), float(r["entry"]),
                int(r["targets_hit"]), r["reason"] == "SL") for r in closed]
    rows += [row(n, p, p["entry"], p.get("hit", 0), False) for n, p in trades.items()]
    if not rows:
        return
    clock = now.strftime("%H:%M")
    slot = f"{now.hour}:{now.minute // 30 * 30:02d}"
    due = [x for x in ("15:35", "23:30") if clock >= x and x not in sent.get("final", [])]
    if due or len(closed) > sent["closed"] or sent["slot"] != slot:
        send_images(rows, clock, day, "📊 दिन की रिपोर्ट" if due else "📋 लाइव स्टेटस")
        sent.update(slot=slot, closed=len(closed), final=sent.get("final", []) + due)
        save()


m.send = send
m.hourly = candles
before = load_state()
try:
    m.main()
finally:
    try:
        report(before)
    except Exception as e:
        print("रिपोर्ट नहीं भेजी जा सकी:", type(e).__name__, e if isinstance(e, RuntimeError) else "")
