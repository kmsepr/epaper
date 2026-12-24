import html
import os
import threading
import xml.etree.ElementTree as ET
from pathlib import Path

import feedparser
import requests
from bs4 import BeautifulSoup
from flask import Flask, Response, jsonify, request

app = Flask(__name__)

# ============================================================
# CONFIG
# ============================================================

XML_FOLDER = Path(os.environ.get("XML_FOLDER", "telegram_xml"))

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_WEBHOOK_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")

TELEGRAM_CHANNELS = {
    "Pathravarthakal": "https://t.me/s/Pathravarthakal",
    "DailyCa": "https://t.me/s/DailyCAMalayalam",
}

XML_FOLDER.mkdir(parents=True, exist_ok=True)
_feed_lock = threading.Lock()

# ============================================================
# TELEGRAM FEED (ON-DEMAND, STALE-SAFE)
# ============================================================

def fetch_telegram_xml(name: str, url: str) -> bool:
    with _feed_lock:
        try:
            resp = requests.get(
                url,
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=15,
            )
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")

            rss_root = ET.Element("rss", version="2.0")
            channel = ET.SubElement(rss_root, "channel")
            ET.SubElement(channel, "title").text = f"{name} Telegram Feed"

            for msg in soup.select(".tgme_widget_message_wrap")[:80]:
                date_tag = msg.select_one("a.tgme_widget_message_date")
                link = date_tag.get("href", url) if date_tag else url
                text_tag = msg.select_one(".tgme_widget_message_text")
                desc_html = text_tag.decode_contents() if text_tag else ""
                clean_text = BeautifulSoup(desc_html, "html.parser").get_text(" ", strip=True)

                item = ET.SubElement(channel, "item")
                ET.SubElement(item, "title").text = clean_text[:100]
                ET.SubElement(item, "link").text = link
                ET.SubElement(item, "description").text = clean_text

            xml_path = XML_FOLDER / f"{name}.xml"
            tmp_path = XML_FOLDER / f".{name}.xml.tmp"
            ET.ElementTree(rss_root).write(tmp_path, encoding="utf-8", xml_declaration=True)
            tmp_path.replace(xml_path)
            return True
        except Exception as exc:
            print("[Telegram Error]", name, exc)
            return False


# ============================================================
# HEALTH, FAVICON & FEED ROUTES
# ============================================================

@app.route("/health")
def health():
    return jsonify({"status": "ok"}), 200


@app.route("/favicon.ico")
def favicon():
    return Response(status=204)


@app.route("/telegram/<channel_name>")
def telegram_html(channel_name: str):
    if channel_name not in TELEGRAM_CHANNELS:
        return "Invalid channel", 404

    xml_path = XML_FOLDER / f"{channel_name}.xml"
    if request.args.get("refresh") == "1" or not xml_path.exists():
        fetch_telegram_xml(channel_name, TELEGRAM_CHANNELS[channel_name])

    entries = []
    if xml_path.exists():
        feed = feedparser.parse(str(xml_path))
        entries = list(feed.entries)[::-1][:50]

    posts = "".join(
        f"<div class='post-card'><p>{html.escape(entry.get('description', ''))}</p></div>"
        for entry in entries
    ) or "<div class='post-card'><p>No posts cached yet. Tap Refresh.</p></div>"

    return f"""<!DOCTYPE html>
<html lang="ml">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(channel_name)}</title>
<style>
body{{font-family:system-ui,sans-serif;background:#f5f7fb;margin:0;padding:12px}}
.header{{display:flex;justify-content:space-between;align-items:center;margin-bottom:14px;gap:8px}}
.btn{{background:#00695c;color:#fff;padding:8px 14px;border-radius:10px;text-decoration:none;font-weight:700;font-size:14px}}
.post-card{{background:#fff;padding:12px 14px;border-radius:12px;margin-bottom:10px;box-shadow:0 2px 6px rgba(0,0,0,.05);line-height:1.6}}
.back{{background:#e8eef7;color:#1565c0;margin-right:auto}}
</style>
</head>
<body>
<div class="header">
  <a class="btn back" href="/">Home</a>
  <h2 style="margin:0;font-size:18px">{html.escape(channel_name)}</h2>
  <a class="btn" href="?refresh=1">Refresh</a>
</div>
{posts}
</body>
</html>"""


# ============================================================
# HOME (KEYPAD, ANDROID & LAPTOP GRID)
# ============================================================

@app.route("/")
def home():
    return """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>CA Blockbuster</title>
<style>
*{box-sizing:border-box}
body{margin:0;padding:16px;font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:#f0f4ff;color:#151522;min-height:100vh}
.wrap{max-width:900px;margin:0 auto}
h1{margin:4px 0 18px;text-align:center;font-size:26px;color:#1f2937}
.grid{display:grid;gap:16px;grid-template-columns:repeat(2,minmax(0,1fr))}
.tile{display:flex;flex-direction:column;align-items:center;justify-content:center;min-height:150px;padding:20px 14px;border-radius:20px;text-decoration:none;color:#fff;font-weight:800;text-align:center;box-shadow:0 8px 20px rgba(0,0,0,.12);border:3px solid transparent;outline:none}
.tile:focus,.tile:hover{border-color:#111827}
.key-badge{display:inline-block;font-size:12px;font-weight:800;background:rgba(255,255,255,.25);padding:2px 8px;border-radius:999px;margin-bottom:8px}
.icon{font-size:38px;line-height:1;margin-bottom:10px}
.label{font-size:18px;line-height:1.25}
.t1{background:#2563eb}.t2{background:#059669}
@media (max-width:360px){
  body{padding:8px}
  .grid{grid-template-columns:1fr;gap:8px}
  .tile{min-height:72px;padding:12px 10px;border-radius:12px;flex-direction:row;justify-content:flex-start;gap:10px;text-align:left}
  .key-badge,.icon{margin:0}.icon{font-size:24px}.label{font-size:15px}
}
@media (min-width:900px){
  body{padding:36px 24px}
  .grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:22px}
  .tile{min-height:220px;padding:28px 18px}.icon{font-size:50px}.label{font-size:20px}
}
</style>
</head>
<body>
<div class="wrap">
  <h1>CA Blockbuster</h1>
  <div class="grid">
    <a class="tile t1" href="/telegram/Pathravarthakal" accesskey="1" data-key="1"><span class="key-badge">1</span><span class="icon">📰</span><span class="label">Pathravarthakal</span></a>
    <a class="tile t2" href="/telegram/DailyCa" accesskey="2" data-key="2"><span class="key-badge">2</span><span class="icon">📅</span><span class="label">Daily CA</span></a>
  </div>
</div>
<script>
document.addEventListener("keydown", function (e) {
  if (e.ctrlKey || e.altKey || e.metaKey) return;
  var link = document.querySelector('a[data-key="' + e.key + '"]');
  if (link) { e.preventDefault(); window.location.href = link.href; }
});
</script>
</body>
</html>"""


# ============================================================
# TELEGRAM BOT WEBHOOK
# ============================================================

WELCOME_TEXT = (
    "🎓 *Welcome to CA Blockbuster!*\n\n"
    "Your Kerala PSC Current Affairs updates platform."
)


def send_telegram_welcome(chat_id: int | str):
    if not TELEGRAM_BOT_TOKEN:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": WELCOME_TEXT,
                "parse_mode": "Markdown",
            },
            timeout=10,
        )
    except Exception as exc:
        print("[Telegram Send Error]", exc)


@app.route("/telegram/webhook", methods=["POST"])
def telegram_webhook():
    if TELEGRAM_WEBHOOK_SECRET:
        header_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if header_secret != TELEGRAM_WEBHOOK_SECRET:
            return jsonify({"ok": False}), 403

    data = request.get_json(silent=True) or {}
    chat_id = ((data.get("message") or {}).get("chat") or {}).get("id")
    if chat_id:
        threading.Thread(target=send_telegram_welcome, args=(chat_id,), daemon=True).start()
    return jsonify({"ok": True})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    app.run(host="0.0.0.0", port=port)
