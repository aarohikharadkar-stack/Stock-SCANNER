import csv
from html import escape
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

# ---------- इमेज रिपोर्ट ----------

TITLE = "15 मिनट चार्ट पे आज के सिग्नल"
NAVY, WHITE, GRID = (22, 40, 70), (255, 255, 255), (180, 190, 210)
RED, GREEN, BLUE = (205, 40, 40), (30, 145, 70), (55, 95, 165)
LIGHT_RED, LIGHT_GREEN = (252, 220, 220), (214, 242, 222)
DEJAVU = "/usr/share/fonts/truetype/dejavu/DejaVuSans{}.ttf"
NOTO = "/usr/share/fonts/truetype/noto/NotoSansDevanagari-{}.ttf"
WIDTHS = [330, 270, 190, 190, 190, 190, 190, 260, 420]  # कॉलम की चौड़ाई
HEADS = [("स्टॉक", "STOCK"), ("सिग्नल टाइम", "SIGNAL TIME"), ("बाय प्राइस", "BUY"), ("स्टॉप लॉस", "STOP LOSS"),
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
    img = Image.new("RGB", (total_w, height), (14, 22, 36))
    d = ImageDraw.Draw(img)

    # ऊपर का बैनर: नीले से नारंगी रंग
    for x in range(40, total_w - 40):
        k = x / total_w
        d.line([(x, 30), (x, 260)], fill=tuple(int(a + (b - a) * k) for a, b in zip((19, 36, 63), (224, 82, 15))))
    # ऊपर जाता तीर
    d.line([(1970, 225), (2060, 140), (2110, 180), (2215, 80)], fill=(70, 200, 90), width=18)
    d.polygon([(2245, 55), (2170, 70), (2230, 128)], fill=(70, 200, 90))

    write(100, 145, t("15 मिनट चार्ट पे आज के सिग्नल", "TODAY'S SIGNALS ON 15 MIN CHART"), 70, WHITE, True)
    write(100, 220, f"{day}  |  {clock}", 34, WHITE, True)

    y = 290
    x = 40
    order = [0, 2, 1, 3, 4, 5, 6, 7, 8]  # बाय प्राइस पहले, फिर बाइंग टाइम
    for c in order:
        w, (hi, en) = WIDTHS[c], HEADS[c]
        if c == 1:
            hi, en = "बाइंग टाइम", "BUY TIME"
        d.rectangle([x, y, x + w, y + 120], fill=(26, 39, 64), outline=(43, 62, 92), width=2)
        write(x, y + 58, t(hi, en), 36, WHITE, True, w)
        write(x, y + 98, en, 22, (140, 160, 190), False, w)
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
        values = [r["name"], r["at"], r["entry"], r["sl"], *r["targets"], r["source"], status]
        x = 40
        for col in order:
            w, v = WIDTHS[col], values[col]
            fill = (18, 29, 48) if i % 2 == 0 else (23, 35, 56)
            color, bold = (232, 238, 248), col == 0
            if col == 2:
                color, bold = (124, 192, 255), True
            if col == 3 and stopped:
                fill, color, bold = (58, 28, 34), (255, 107, 94), True
            if col in (4, 5, 6) and hit >= col - 3:
                fill, color, bold = (20, 55, 47), (62, 224, 138), True
            d.rectangle([x, y, x + w, y + 90], fill=fill, outline=(43, 62, 92), width=2)
            if col == 8:
                d.rounded_rectangle([x + 12, y + 14, x + w - 12, y + 76], 12, fill=badge)
                color, bold = WHITE, True
            text = v if isinstance(v, str) else f"{v:,.2f}"
            write(x, y + 57, text, 32, color, bold, w)
            x += w
        y += 90

    counts = [sum(r["sl_hit"] for r in rows)] + [sum(r["hit"] >= n for r in rows) for n in (1, 2, 3)]
    d.rectangle([40, y + 20, total_w - 40, y + 90], fill=(26, 39, 64))
    write(40, y + 68, f"TOTAL: {len(rows)}   |   SL HIT: {counts[0]}   |   T1: {counts[1]}   |   "
          f"T2: {counts[2]}   |   T3: {counts[3]}", 34, WHITE, True, total_w - 80)
    write(40, y + 145, t("नोट: केवल शैक्षणिक उद्देश्यों के लिए (पेपर ट्रेडिंग)",
                         "For educational purposes only (paper trading)"), 28, (160, 178, 205), False, total_w - 80)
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
    send_page(rows, clock, day, found.group(), chat)


def send_page(rows, clock, day, token, chat):
    """क्लिक होने वाली रिपोर्ट: स्टेटस दबाओ तो चार्ट, टाइम दबाओ तो सिग्नल मैसेज।"""
    def money(v):
        return v if isinstance(v, str) else f"{v:,.2f}"

    body = ""
    for r in rows:
        links = m.buttons(r["link"])[0]
        trade_url, share_url = escape(links[0]["url"]), escape(links[-1]["url"])
        at = escape(r["at"])
        if r.get("msg") and chat.startswith("-100"):
            at = f'<a class="t" href="https://t.me/c/{chat[4:]}/{r["msg"]}">💬 {at}</a>'
        if r["sl_hit"]:
            kind, status = "sl", "✖ स्टॉप लॉस हिट"
        elif r["hit"]:
            kind, status = "ok", f"✔ टारगेट {r['hit']} हिट"
        else:
            kind, status = "run", "बाइंग चालू है"
        cells = [f'<td class="name"><a href="{share_url}">📈 {escape(r["name"])}</a></td>',
                 f"<td>₹{money(r['entry'])}</td>", f"<td>{at}</td>",
                 f'<td class="{"red" if r["sl_hit"] else ""}">{money(r["sl"])}</td>']
        cells += [f'<td class="{"green" if r["hit"] > i else ""}">{money(t)}</td>'
                  for i, t in enumerate(r["targets"])]
        cells += [f"<td>{escape(r['source'])}</td>",
                  f'<td><a class="badge {kind}" href="{trade_url}">{status} ↗</a></td>']
        body += "<tr>" + "".join(cells) + "</tr>"
    heads = ["स्टॉक", "बाय प्राइस", "बाइंग टाइम", "स्टॉप लॉस", "टारगेट 1", "टारगेट 2",
             "टारगेट 3", "सॉफ्टवेयर", "स्टेटस"]
    page = f"""<!doctype html><html lang="hi"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{TITLE}</title><style>
body{{margin:0;padding:12px;background:#0e1624;color:#e8eef8;font-family:sans-serif}}
header{{background:linear-gradient(100deg,#13243f 45%,#e0520f);border-radius:14px;padding:16px}}
h1{{margin:0 0 8px;font-size:22px}}
.wrap{{overflow-x:auto;margin-top:12px;border:1px solid #2b3e5c;border-radius:10px}}
table{{border-collapse:collapse;white-space:nowrap;width:100%;font-size:14px}}
th,td{{border:1px solid #2b3e5c;padding:11px 10px;text-align:center}}
th{{background:#1a2740}} td{{background:#121d30}}
th:first-child,td.name{{position:sticky;left:0;text-align:left}}
a{{color:#fff;text-decoration:none;font-weight:bold}} a.t{{color:#8cc8ff}}
.green{{color:#3ee08a;background:#14372f;font-weight:bold}}
.red{{color:#ff6b5e;background:#3a1c22;font-weight:bold}}
.badge{{display:inline-block;padding:7px 12px;border-radius:8px;border:1px solid}}
.ok{{color:#3ee08a;background:#10382a}} .sl{{color:#ff6b5e;background:#3a1c22}}
.run{{color:#7cc0ff;background:#142c4d}}</style></head><body>
<header><h1>{TITLE}</h1>{day} &nbsp;|&nbsp; {clock}</header>
<div class="wrap"><table><tr>{"".join(f"<th>{h}</th>" for h in heads)}</tr>{body}</table></div>
<p>स्टेटस या स्टॉक का नाम दबाएँ: TradingView चार्ट। नोट: केवल पेपर ट्रेडिंग।</p></body></html>"""
    r = requests.post(f"https://api.telegram.org/bot{token}/sendDocument",
                      data={"chat_id": chat, "caption": "👆 क्लिक वाली रिपोर्ट, खोलने के लिए दबाएँ"},
                      files={"document": ("signals.html", page.encode(), "text/html")}, timeout=60)
    if not r.ok:
        print("HTML रिपोर्ट नहीं भेजी गई:", r.status_code)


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
    return {"msg": p.get("msg"), "at": p.get("at") or "-", "link": label, "name": title, "entry": entry, "sl": p.get("sl", "-"),
            "targets": p.get("targets", ["-", "-", "-"]), "source": source or "-",
            "hit": hit, "sl_hit": sl_hit}


def old_time(name):
    """पुराने ट्रेड का समय: state फ़ाइल में वह ट्रेड पहली बार कब सेव हुआ था।"""
    try:
        if os.path.exists(".git/shallow"):
            subprocess.run(["git", "fetch", "--unshallow", "-q"], capture_output=True, timeout=120)
        out = subprocess.run(["git", "log", "--reverse", "--format=%ct", "-S", json.dumps(name),
                              "--", m.STATE_FILE], capture_output=True, text=True, timeout=60).stdout.split()
        return datetime.fromtimestamp(int(out[0]), m.IST).strftime("%d-%b %I:%M %p") if out else None
    except Exception:
        return None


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
            at = book.get(name, {}).get("at")
            if not at and name not in before.get("open", {}):
                at = now.strftime("%d-%b %I:%M %p")
            book[name] = {k: p[k] for k in ("side", "entry", "sl", "targets")}
            book[name]["at"] = at or old_time(name)
            book[name]["msg"] = p.get("msg")
    closed = closed_today(day)
    for r in closed:
        old = book.setdefault(r["name"], {"side": r["side"]})
        if not old.get("at"):
            old["at"] = old_time(r["name"])

    def save():
        state["report"] = sent
        with open(m.STATE_FILE, "w") as f:
            json.dump(state, f)

    save()
    rows = [row(r["name"], book.get(r["name"], {"side": r["side"]}), float(r["entry"]),
                int(r["targets_hit"]), r["reason"] == "SL") for r in closed]
    rows += [row(n, book.get(n, p), p["entry"], p.get("hit", 0), False) for n, p in trades.items()]
    if not rows:
        return
    clock = now.strftime("%H:%M")
    slot = f"{now.hour}:{now.minute // 30 * 30:02d}"
    due = [x for x in ("15:35", "23:30") if clock >= x and x not in sent.get("final", [])]
    if due or len(closed) > sent["closed"] or sent["slot"] != slot:
        send_images(rows, clock, day, "📊 दिन की रिपोर्ट" if due else "📋 लाइव स्टेटस")
        sent.update(slot=slot, closed=len(closed), final=sent.get("final", []) + due)
        save()


# ---------- नए सिग्नल का चार्ट (BUY और SELL) ----------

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

SIGNALS, CANDLES, KEYS = [], {}, {}
_hourly, _option, _message = m.hourly, m.option_trade, m.message
_stocks, _mcx = m.fo_stocks, m.commodities


def hourly_saved(key, token, now):
    CANDLES[key] = _hourly(key, token, now)
    return CANDLES[key]


def stocks_saved():
    out = _stocks()
    KEYS.update(out)
    KEYS.update(m.INDICES)
    return out


def mcx_saved(today):
    out, missing = _mcx(today)
    KEYS.update(out)
    return out, missing


def option_saved(name, key, s, token, state):
    ok = _option(name, key, s, token, state)
    if ok:
        for label, p in state["open"].items():
            if label.startswith(name + " ") and label.endswith("|" + s["source"]):
                full = label.split("|")[0]
                trade = (" ".join(full.split()[:3]), p["entry"], p.get("msg"), full)
        SIGNALS.append((name, key, s, trade))
    return ok


def message_saved(name, s):
    SIGNALS.append((name, KEYS.get(name), s, None))
    return _message(name, s)


m.hourly, m.option_trade, m.message = hourly_saved, option_saved, message_saved
m.fo_stocks, m.commodities = stocks_saved, mcx_saved


def swings(data, price):
    """कीमत के नीचे के दो सपोर्ट और ऊपर के दो रेज़िस्टेंस।"""
    lows, highs = [], []
    for i in range(2, len(data) - 2):
        near = data[i - 2:i + 3]
        if data[i]["l"] == min(c["l"] for c in near):
            lows.append(data[i]["l"])
        if data[i]["h"] == max(c["h"] for c in near):
            highs.append(data[i]["h"])
    return (sorted({round(v, 2) for v in lows if v < price}, reverse=True)[:2],
            sorted({round(v, 2) for v in highs if v > price})[:2])


def draw_chart(name, data, s, trade):
    from PIL import Image, ImageDraw, ImageFont
    full, data = data, data[-70:]

    def font(size, bold=True):
        return ImageFont.truetype(DEJAVU.format("-Bold" if bold else ""), size)

    img = Image.new("RGB", (1200, 1500), (246, 248, 255))
    d = ImageDraw.Draw(img)
    buy = s["side"] == "BUY"
    main_color = GREEN if buy else RED
    price = data[-1]["c"]
    day = data[-1]["t"].date()
    old = [c["c"] for c in full if c["t"].date() < day]
    change = (price - old[-1]) / old[-1] * 100 if old else 0
    today = [c for c in full if c["t"].date() == day]
    volume = sum(c["v"] for c in today)
    vwap = (sum((c["h"] + c["l"] + c["c"]) / 3 * c["v"] for c in today) / volume) if volume else None
    supports, resists = swings(data, price)
    bull, bear = s.get("blocks") or (None, None)
    PURPLE, PINK, ORANGE, TEAL = (88, 50, 170), (205, 45, 130), (225, 115, 20), (0, 130, 140)

    def num(v):
        return f"{v:,.2f}"

    def zone(z):
        return f"{num(z[0])} - {num(z[1])}" if z else "-"

    # रंगीन हेडर
    for x in range(1200):
        k = x / 1199
        d.line([(x, 0), (x, 180)], fill=tuple(int(a + (b - a) * k) for a, b in zip(PURPLE, PINK)))
    d.text((40, 30), name, font=font(56), fill=WHITE)
    d.text((40, 108), num(price), font=font(46), fill=(255, 222, 90))
    d.rounded_rectangle([360, 112, 640, 164], 26, fill=WHITE)
    d.text((500, 138), f"{change:+.2f}% today", font=font(28),
           fill=GREEN if change >= 0 else RED, anchor="mm")
    d.rounded_rectangle([870, 30, 1160, 105], 18, fill=main_color, outline=WHITE, width=4)
    d.text((1015, 67), f"{s['side']} SIGNAL", font=font(30), fill=WHITE, anchor="mm")
    now = datetime.now(m.IST)
    d.text((1160, 140), f"TIME: {now:%d-%b %I:%M %p}", font=font(28), fill=WHITE, anchor="rm")

    # Entry, SL और टारगेट के रंगीन कार्ड
    cards = [("ENTRY", s["entry"], BLUE), ("STOP LOSS", s["sl"], RED)]
    cards += [(f"TARGET {n + 1}", t, GREEN) for n, t in enumerate(s["targets"])]
    for i, (k, v, color) in enumerate(cards):
        x = 30 + i * 230
        d.rounded_rectangle([x, 200, x + 220, 310], 18, fill=color)
        d.text((x + 110, 232), k, font=font(24), fill=WHITE, anchor="mm")
        d.text((x + 110, 278), num(v), font=font(32), fill=WHITE, anchor="mm")

    risk = abs(s["entry"] - s["sl"])
    info = [("SCORE", f"{s['score']}/10", PURPLE), ("RSI", f"{s['rsi']:.0f}", ORANGE),
            ("VOLUME", f"{s['ratio']:.1f}x avg", TEAL), ("VWAP", num(vwap) if vwap else "-", BLUE),
            ("PRICE vs VWAP", ("ABOVE" if price > vwap else "BELOW") if vwap else "-", PINK),
            ("R:R (T3)", f"1 : {abs(s['targets'][2] - s['entry']) / risk:.1f}", ORANGE),
            ("SOURCE", s["source"], PURPLE),
            ("CANDLE", datetime.fromisoformat(s["time"]).strftime("%d-%b %H:%M"), TEAL)]
    for i, (k, v, color) in enumerate(info):
        x, yy = 30 + (i % 4) * 288, 330 + (i // 4) * 100
        d.rounded_rectangle([x, yy, x + 276, yy + 88], 14, fill=WHITE, outline=color, width=3)
        d.text((x + 138, yy + 25), k, font=font(20), fill=color, anchor="mm")
        d.text((x + 138, yy + 60), v, font=font(30), fill=NAVY, anchor="mm")
    d.rounded_rectangle([30, 535, 594, 590], 14, fill=LIGHT_GREEN)
    d.text((312, 562), f"BULLISH OB  {zone(bull)}", font=font(24), fill=GREEN, anchor="mm")
    d.rounded_rectangle([606, 535, 1170, 590], 14, fill=LIGHT_RED)
    d.text((888, 562), f"BEARISH OB  {zone(bear)}", font=font(24), fill=RED, anchor="mm")
    if trade:
        d.rounded_rectangle([30, 598, 1170, 650], 14, fill=(255, 238, 190))
        d.text((600, 624), f"PAPER OPTION:  {trade[0]}  @  {num(trade[1])}",
               font=font(28), fill=NAVY, anchor="mm")

    levels = [("ENTRY", s["entry"], BLUE), ("SL", s["sl"], RED)]
    levels += [(f"T{n + 1}", t, GREEN) for n, t in enumerate(s["targets"])]
    levels += [(f"S{n + 1}", v, (90, 140, 110)) for n, v in enumerate(supports)]
    levels += [(f"R{n + 1}", v, (170, 100, 100)) for n, v in enumerate(resists)]
    prices = [v for _, v, _ in levels] + [c["h"] for c in data] + [c["l"] for c in data]
    low, high = min(prices), max(prices)
    pad = (high - low) * 0.05 or 1
    low, high = low - pad, high + pad

    def y(v):
        return 675 + (high - v) / (high - low) * 625

    for z, fill in ((bull, LIGHT_GREEN), (bear, LIGHT_RED)):
        if z and z[1] > low and z[0] < high:
            d.rectangle([30, y(min(z[1], high)), 970, y(max(z[0], low))], fill=fill)
    step = 940 / len(data)
    top = max((c["v"] for c in data), default=0) or 1
    for i, c in enumerate(data):
        x = 30 + i * step + step / 2
        color = GREEN if c["c"] >= c["o"] else RED
        d.line([(x, y(c["h"])), (x, y(c["l"]))], fill=color, width=2)
        a1, b1 = sorted([y(c["o"]), y(c["c"])])
        half = max(min(step * 0.35, 12), 1)
        d.rectangle([x - half, a1, x + half, max(b1, a1 + 2)], fill=color)
        d.rectangle([x - half, 1440 - c["v"] / top * 110, x + half, 1440], fill=color)
    last = -100
    for label, v, color in sorted(levels, key=lambda z: -z[1]):
        d.line([(30, y(v)), (970, y(v))], fill=color, width=3 if label[0] not in "SR" or label == "SL" else 1)
        ly = max(y(v) - 12, last + 26)
        last = ly
        d.text((985, ly), f"{label} {num(v)}", font=font(21), fill=color)
    d.text((30, 1455), "15 MIN  |  " + data[0]["t"].strftime("%d-%b") + " to "
           + data[-1]["t"].strftime("%d-%b %H:%M") + "  |  PAPER TRADING", font=font(24), fill=NAVY)
    return img


def send_charts():
    if not SIGNALS:
        return
    found = re.search(r"\d+:[A-Za-z0-9_-]{30,}", os.environ.get("TELEGRAM_TOKEN", ""))
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip().strip("\"'")
    if not found or not chat:
        return
    prepare()
    for name, key, s, trade in SIGNALS:
        try:
            if not CANDLES.get(key):
                continue
            buf = io.BytesIO()
            draw_chart(name, CANDLES[key], s, trade).save(buf, "PNG")
            form = {"chat_id": chat, "caption": f"📈 {name} {s['side']} - {s['source']} (15 मिनट)"}
            form["reply_markup"] = json.dumps(
                {"inline_keyboard": m.buttons(trade[3] if trade else name)})
            if trade and trade[2]:
                form["reply_parameters"] = json.dumps(
                    {"message_id": trade[2], "allow_sending_without_reply": True})
            r = requests.post(f"https://api.telegram.org/bot{found.group()}/sendPhoto", data=form,
                              files={"photo": ("chart.png", buf.getvalue(), "image/png")}, timeout=60)
            if not r.ok:
                print("चार्ट नहीं भेजा गया:", r.status_code)
        except Exception as e:
            print("चार्ट नहीं भेजा गया:", type(e).__name__)


before = load_state()
try:
    m.main()
finally:
    try:
        send_charts()
    except Exception as e:
        print("चार्ट नहीं भेजा गया:", type(e).__name__)
    try:
        report(before)
    except Exception as e:
        print("रिपोर्ट नहीं भेजी जा सकी:", type(e).__name__, e if isinstance(e, RuntimeError) else "")
