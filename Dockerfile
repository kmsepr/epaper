import html
import io
import json
import os
import re
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import feedparser
import firebase_admin
import requests
from bs4 import BeautifulSoup
from firebase_admin import credentials, firestore
from flask import Flask, Response, jsonify, request, send_file
from pypdf import PdfReader

app = Flask(__name__)

# ============================================================
# FIRESTORE
# ============================================================

_firestore_db = None


def get_firestore():
    global _firestore_db
    if _firestore_db is not None:
        return _firestore_db

    firebase_json = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON")
    if not firebase_json:
        raise RuntimeError("FIREBASE_SERVICE_ACCOUNT_JSON is not configured")

    try:
        service_account_info = json.loads(firebase_json)
    except json.JSONDecodeError as e:
        raise RuntimeError("FIREBASE_SERVICE_ACCOUNT_JSON is not valid JSON") from e

    if not firebase_admin._apps:
        firebase_admin.initialize_app(credentials.Certificate(service_account_info))

    _firestore_db = firestore.client()
    return _firestore_db


# ============================================================
# CONFIG
# ============================================================

XML_FOLDER = "telegram_xml"
EPUB_FONT_PATH = Path("static/fonts/NotoSansMalayalam-Regular.ttf")

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
WEBAPP_QUIZ_URL = os.environ.get(
    "WEBAPP_QUIZ_URL",
    "https://zippy-gretta-pscjunction-b779efe8.koyeb.app/quiz",
)

TELEGRAM_CHANNELS = {
    "Pathravarthakal": "https://t.me/s/Pathravarthakal",
    "DailyCa": "https://t.me/s/DailyCAMalayalam",
}

os.makedirs(XML_FOLDER, exist_ok=True)

_updater_started = False
_updater_lock = threading.Lock()
_feed_lock = threading.Lock()


# ============================================================
# TELEGRAM FEED (NO AUDIO, NO ARCHIVE)
# ============================================================

def fetch_telegram_xml(name, url):
    with _feed_lock:
        try:
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
            r.raise_for_status()
            soup = BeautifulSoup(r.text, "html.parser")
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

            xml_path = os.path.join(XML_FOLDER, f"{name}.xml")
            ET.ElementTree(rss_root).write(xml_path, encoding="utf-8", xml_declaration=True)
            print("[Feed Updated]", name)
        except Exception as e:
            print("[Telegram Error]", name, e)


def telegram_updater():
    # Let HTTP bind and pass startup health checks before first scrape
    time.sleep(10)
    while True:
        for name, url in TELEGRAM_CHANNELS.items():
            fetch_telegram_xml(name, url)
        time.sleep(600)


def start_background_updater():
    global _updater_started
    with _updater_lock:
        if _updater_started:
            return
        _updater_started = True
        threading.Thread(target=telegram_updater, daemon=True).start()


# ============================================================
# FAVICON & TELEGRAM FEED PAGES
# ============================================================

@app.route("/favicon.ico")
def favicon():
    return Response(status=204)


@app.route("/telegram/<channel_name>")
def telegram_html(channel_name):
    if channel_name not in TELEGRAM_CHANNELS:
        return "Invalid channel", 404

    path = os.path.join(XML_FOLDER, f"{channel_name}.xml")
    if request.args.get("refresh") == "1" or not os.path.exists(path):
        fetch_telegram_xml(channel_name, TELEGRAM_CHANNELS[channel_name])

    feed = feedparser.parse(path)
    posts = "".join(
        f"<div class='post-card'><p>{html.escape(entry.get('description', ''))}</p></div>"
        for entry in list(feed.entries)[::-1][:50]
    )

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
.post-card{{background:#fff;padding:12px 14px;border-radius:12px;margin-bottom:10px;box-shadow:0 2px 6px rgba(0,0,0,.05);line-height:1.55}}
.back{{background:#e8eef7;color:#1565c0;margin-right:auto}}
</style>
</head>
<body>
<div class="header">
  <a class="btn back" href="/">← Home</a>
  <h2 style="margin:0;font-size:18px">{html.escape(channel_name)}</h2>
  <a class="btn" href="?refresh=1">↻ Refresh</a>
</div>
{posts}
</body>
</html>"""


# ============================================================
# HOME (RESPONSIVE LARGE GRID: KEYPAD, ANDROID, LAPTOP)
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
body{
  margin:0;
  padding:16px;
  font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
  background:#f0f4ff;
  color:#151522;
  min-height:100vh;
}
.wrap{
  max-width:1100px;
  margin:0 auto;
}
h1{
  margin:4px 0 18px;
  text-align:center;
  font-size:26px;
  color:#1f2937;
}
.grid{
  display:grid;
  gap:16px;
  grid-template-columns:repeat(2,minmax(0,1fr)); /* Default: Android */
}
.tile{
  display:flex;
  flex-direction:column;
  align-items:center;
  justify-content:center;
  min-height:150px;
  padding:20px 14px;
  border-radius:20px;
  text-decoration:none;
  color:#fff;
  font-weight:800;
  text-align:center;
  box-shadow:0 8px 20px rgba(0,0,0,.12);
  border:3px solid transparent;
  outline:none;
  transition:transform .12s,border-color .12s;
}
.tile:focus,.tile:hover{
  border-color:#111827;
  transform:translateY(-2px);
}
.tile:active{
  transform:scale(.97);
}
.key-badge{
  display:inline-block;
  font-size:12px;
  font-weight:800;
  background:rgba(255,255,255,.25);
  padding:2px 8px;
  border-radius:999px;
  margin-bottom:8px;
}
.icon{
  font-size:38px;
  line-height:1;
  margin-bottom:10px;
}
.label{
  font-size:18px;
  line-height:1.25;
}
.t1{background:#2563eb}
.t2{background:#059669}
.t3{background:#7c3aed}
.t4{background:#ea580c}

/* Keypad / Small feature phone screens */
@media (max-width:360px){
  body{padding:8px}
  h1{font-size:18px;margin-bottom:10px}
  .grid{grid-template-columns:1fr;gap:8px}
  .tile{
    min-height:72px;
    padding:12px 10px;
    border-radius:12px;
    flex-direction:row;
    justify-content:flex-start;
    gap:10px;
    text-align:left;
  }
  .key-badge{margin:0;font-size:12px}
  .icon{font-size:24px;margin:0}
  .label{font-size:15px}
}

/* Laptop / Desktop wide screens */
@media (min-width:900px){
  body{padding:36px 24px}
  h1{font-size:34px;margin-bottom:28px}
  .grid{grid-template-columns:repeat(4,minmax(0,1fr));gap:22px}
  .tile{min-height:220px;padding:28px 18px}
  .icon{font-size:50px}
  .label{font-size:20px}
}
</style>
</head>
<body>
<div class="wrap">
  <h1>CA Blockbuster</h1>
  <div class="grid">
    <a class="tile t1" href="/telegram/Pathravarthakal" accesskey="1" data-key="1">
      <span class="key-badge">1</span>
      <span class="icon">📰</span>
      <span class="label">Pathravarthakal</span>
    </a>
    <a class="tile t2" href="/telegram/DailyCa" accesskey="2" data-key="2">
      <span class="key-badge">2</span>
      <span class="icon">📅</span>
      <span class="label">Daily CA</span>
    </a>
    <a class="tile t3" href="/pdf-to-epub" accesskey="3" data-key="3">
      <span class="key-badge">3</span>
      <span class="icon">📚</span>
      <span class="label">PDF to EPUB</span>
    </a>
    <a class="tile t4" href="/quiz" accesskey="4" data-key="4">
      <span class="key-badge">4</span>
      <span class="icon">🎓</span>
      <span class="label">Open Quiz</span>
    </a>
  </div>
</div>
<script>
document.addEventListener("keydown", function (e) {
  if (e.ctrlKey || e.altKey || e.metaKey) return;
  var link = document.querySelector('a[data-key="' + e.key + '"]');
  if (link) {
    e.preventDefault();
    window.location.href = link.href;
  }
});
</script>
</body>
</html>"""


# ============================================================
# PDF TO EPUB (MALAYALAM CONJUNCTS, SUB-LETTERS & CHILLU SAFE)
# ============================================================

CHILLU_MAP = {
    "\u0d23\u0d4d\u200d": "\u0d7a",  # ൺ
    "\u0d28\u0d4d\u200d": "\u0d7b",  # ൻ
    "\u0d30\u0d4d\u200d": "\u0d7c",  # ർ
    "\u0d32\u0d4d\u200d": "\u0d7d",  # ൽ
    "\u0d33\u0d4d\u200d": "\u0d7e",  # ൾ
    "\u0d15\u0d4d\u200d": "\u0d7f",  # ൿ
}

# Preserve ra-kara (്ര) and conjunct sub-letters by ensuring ZWJ stays intact
RA_KARA_FIXES = [
    (re.compile(r"([\u0d15-\u0d39])\u0d4d\u0d30"), r"\1\u0d4d\u200d\u0d30"),
]


def normalize_malayalam_text(text: str) -> str:
    text = text or ""
    # Do NOT strip \u200d (ZWJ), \u200c (ZWNJ), or \u0d4d (virama)
    text = text.replace("\u200b", "")
    text = unicodedata.normalize("NFC", text)
    for old, new in CHILLU_MAP.items():
        text = text.replace(old, new)
    for pattern, repl in RA_KARA_FIXES:
        text = pattern.sub(repl, text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def build_epub_bytes(title: str, pages: list[str]) -> bytes:
    has_font = EPUB_FONT_PATH.exists()
    font_css = (
        '@font-face { font-family: "MalayalamBody"; src: url("../Fonts/NotoSansMalayalam-Regular.ttf") format("truetype"); font-weight: 400; font-style: normal; }\n'
        if has_font
        else ""
    )
    css = (
        font_css
        + 'html, body { margin:0; padding:0; font-family:"MalayalamBody","Noto Sans Malayalam","Manjari","Rachana",sans-serif; line-height:1.65; text-align:left; hyphens:none; -webkit-hyphens:none; overflow-wrap:break-word; }\n'
        + "p { margin:0 0 0.85em; }\n"
    )

    manifest = [
        '<item id="css" href="Styles/malayalam.css" media-type="text/css"/>',
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
    ]
    if has_font:
        manifest.append('<item id="font-ml" href="Fonts/NotoSansMalayalam-Regular.ttf" media-type="font/ttf"/>')

    spine, nav_items, chapters = [], [], []
    for idx, page_text in enumerate(pages, start=1):
        cid = f"page-{idx:03d}"
        manifest.append(f'<item id="{cid}" href="Text/{cid}.xhtml" media-type="application/xhtml+xml"/>')
        spine.append(f'<itemref idref="{cid}"/>')
        nav_items.append(f'<li><a href="Text/{cid}.xhtml">Page {idx}</a></li>')

        paras = [
            f"<p>{html.escape(' '.join(p.split()))}</p>"
            for p in re.split(r"\n{2,}", page_text)
            if p.strip()
        ] or ["<p></p>"]

        xhtml = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<!DOCTYPE html>\n'
            '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="ml" lang="ml">\n'
            f'<head><meta charset="utf-8"/><title>Page {idx}</title><link rel="stylesheet" href="../Styles/malayalam.css"/></head>\n'
            f"<body><section><h2>Page {idx}</h2>{''.join(paras)}</section></body></html>"
        )
        chapters.append((f"OEBPS/Text/{cid}.xhtml", xhtml))

    container = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        '  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>\n'
        "</container>"
    )
    nav_xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="ml" lang="ml">\n'
        '<head><meta charset="utf-8"/><title>Contents</title></head>\n'
        f'<body><nav epub:type="toc" id="toc"><ol>{"".join(nav_items)}</ol></nav></body></html>'
    )
    modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    content_opf = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        '    <dc:identifier id="uid">urn:uuid:ca-blockbuster-epub</dc:identifier>\n'
        f"    <dc:title>{html.escape(title)}</dc:title>\n"
        "    <dc:language>ml</dc:language>\n"
        f'    <meta property="dcterms:modified">{modified}</meta>\n'
        "  </metadata>\n"
        f"  <manifest>{''.join(manifest)}</manifest>\n"
        f"  <spine>{''.join(spine)}</spine>\n"
        "</package>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/content.opf", content_opf, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/nav.xhtml", nav_xhtml, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/Styles/malayalam.css", css, compress_type=zipfile.ZIP_DEFLATED)
        if has_font:
            zf.write(str(EPUB_FONT_PATH), "OEBPS/Fonts/NotoSansMalayalam-Regular.ttf", compress_type=zipfile.ZIP_DEFLATED)
        for path, content in chapters:
            zf.writestr(path, content, compress_type=zipfile.ZIP_DEFLATED)
    buf.seek(0)
    return buf.getvalue()


@app.route("/pdf-to-epub", methods=["GET", "POST"])
def pdf_to_epub():
    if request.method == "POST":
        upload = request.files.get("pdf_file")
        if not upload or not upload.filename.lower().endswith(".pdf"):
            return "Please upload a valid PDF file.", 400

        reader = PdfReader(io.BytesIO(upload.read()))
        pages = [normalize_malayalam_text(p.extract_text() or "") for p in reader.pages]
        pages = [p for p in pages if p]
        if not pages:
            return "No extractable text found in this PDF.", 400

        title = Path(upload.filename).stem
        epub_bytes = build_epub_bytes(title, pages)
        return send_file(
            io.BytesIO(epub_bytes),
            mimetype="application/epub+zip",
            as_attachment=True,
            download_name=f"{title}.epub",
        )

    return """<!DOCTYPE html>
<html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>PDF to EPUB</title>
<style>body{font-family:system-ui,sans-serif;background:#f5f7fb;padding:16px}.box{max-width:480px;margin:auto;background:#fff;padding:22px;border-radius:16px;box-shadow:0 4px 14px rgba(0,0,0,.06)}a{display:inline-block;margin-bottom:12px;color:#2563eb;text-decoration:none;font-weight:700}button{width:100%;padding:12px;border:0;border-radius:10px;background:#7c3aed;color:#fff;font-weight:700;margin-top:12px;font-size:15px}</style></head>
<body><div class="box"><a href="/">← Home</a><h2>PDF to EPUB</h2>
<form method="post" enctype="multipart/form-data">
  <input type="file" name="pdf_file" accept="application/pdf" required>
  <button type="submit">Convert &amp; Download EPUB</button>
</form></div></body></html>"""


# ============================================================
# TELEGRAM BOT WEBHOOK (CA BLOCKBUSTER)
# ============================================================

WELCOME_TEXT = (
    "🎓 *Welcome to CA Blockbuster!*\n\n"
    "Your Kerala PSC Current Affairs learning platform.\n\n"
    "• Daily practice quizzes\n"
    "• Important exam questions\n"
    "• Instant answers and explanations\n\n"
    "Let's start learning! ❤️"
)


def send_telegram_welcome(chat_id):
    if not TELEGRAM_BOT_TOKEN:
        return
    requests.post(
        f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
        json={
            "chat_id": chat_id,
            "text": WELCOME_TEXT,
            "parse_mode": "Markdown",
            "reply_markup": {
                "inline_keyboard": [
                    [{"text": "🎓 Open Quiz", "web_app": {"url": WEBAPP_QUIZ_URL}}]
                ]
            },
        },
        timeout=15,
    )


@app.route("/telegram/webhook", methods=["POST"])
def telegram_webhook():
    data = request.get_json(silent=True) or {}
    chat_id = ((data.get("message") or {}).get("chat") or {}).get("id")
    if chat_id:
        send_telegram_welcome(chat_id)
    return jsonify({"ok": True})


# ============================================================
# QUIZ ROUTES & APP
# ============================================================

@app.route("/quiz")
@app.route("/quiz/test/<path:test_id>")
def quiz_app(test_id=None):
    firebase_web_config = {
        "apiKey": os.environ.get("FIREBASE_WEB_API_KEY", ""),
        "authDomain": os.environ.get("FIREBASE_WEB_AUTH_DOMAIN", ""),
        "projectId": os.environ.get("FIREBASE_PROJECT_ID", ""),
        "storageBucket": os.environ.get("FIREBASE_STORAGE_BUCKET", ""),
        "messagingSenderId": os.environ.get("FIREBASE_MESSAGING_SENDER_ID", ""),
        "appId": os.environ.get("FIREBASE_WEB_APP_ID", ""),
    }

    config_json = json.dumps(firebase_web_config)

    html_doc = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>CA Blockbuster Quiz</title>
<script src="https://www.gstatic.com/firebasejs/11.10.0/firebase-app-compat.js"></script>
<script src="https://www.gstatic.com/firebasejs/11.10.0/firebase-auth-compat.js"></script>
<script src="https://www.gstatic.com/firebasejs/11.10.0/firebase-firestore-compat.js"></script>
</head>
<body style="font-family:system-ui,sans-serif;padding:24px;text-align:center">
  <a href="/" style="display:inline-block;margin-bottom:16px">← Home</a>
  <h2>CA Blockbuster Quiz</h2>
  <script>
    const firebaseConfig = __FIREBASE_CONFIG__;
    if (firebaseConfig.apiKey && !firebase.apps.length) {
      firebase.initializeApp(firebaseConfig);
    }
  </script>
</body>
</html>"""
    return html_doc.replace("__FIREBASE_CONFIG__", config_json)


start_background_updater()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    app.run(host="0.0.0.0", port=port)
