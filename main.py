import html
import io
import json
import os
import re
import threading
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

try:
    import fitz  # PyMuPDF
except Exception:
    fitz = None

app = Flask(__name__)

# ============================================================
# CONFIG
# ============================================================

MAX_PDF_MB = int(os.environ.get("MAX_PDF_MB", "35"))
app.config["MAX_CONTENT_LENGTH"] = MAX_PDF_MB * 1024 * 1024

XML_FOLDER = Path(os.environ.get("XML_FOLDER", "telegram_xml"))
EPUB_FONT_PATH = Path("static/fonts/NotoSansMalayalam-Regular.ttf")

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_WEBHOOK_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
WEBAPP_QUIZ_URL = os.environ.get(
    "WEBAPP_QUIZ_URL",
    "https://zippy-gretta-pscjunction-b779efe8.koyeb.app/quiz",
)

TELEGRAM_CHANNELS = {
    "Pathravarthakal": "https://t.me/s/Pathravarthakal",
    "DailyCa": "https://t.me/s/DailyCAMalayalam",
}

XML_FOLDER.mkdir(parents=True, exist_ok=True)
_feed_lock = threading.Lock()

DISCOURSE_RE = re.compile(
    r"\b(First|Second|Third|Fourth|Fifth|Sixth|Seventh|Eighth|Ninth|Tenth|"
    r"Eleventh|Twelfth|Thirteenth|Fourteenth|Fifteenth|Sixteenth|Seventeenth|"
    r"Eighteenth|Nineteenth|Twentieth|Twenty-first|Twenty-second|Twenty-third|"
    r"Twenty-fourth|Twenty-fifth|Twenty-sixth|Twenty-seventh|Twenty-eighth|"
    r"Twenty-ninth|Thirtieth|Thirty-first|Thirty-second|Thirty-third|Thirty-fourth|"
    r"Thirty-fifth|Thirty-sixth|Thirty-seventh|Thirty-eighth|Thirty-ninth|Fortieth|"
    r"Forty-first|Forty-second|Forty-third|Forty-fourth|Forty-fifth|Forty-sixth|"
    r"Forty-seventh|Forty-eighth|Forty-ninth|Fiftieth|Fifty-first|Fifty-second|"
    r"Fifty-third|Fifty-fourth|Fifty-fifth|Fifty-sixth|Fifty-seventh|Fifty-eighth|"
    r"Fifty-ninth|Sixtieth|Sixty-first|Sixty-second)\s+Discourse\b",
    re.IGNORECASE,
)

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

    service_account_info = json.loads(firebase_json)
    if not firebase_admin._apps:
        firebase_admin.initialize_app(credentials.Certificate(service_account_info))

    _firestore_db = firestore.client()
    return _firestore_db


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


@app.errorhandler(413)
def payload_too_large(_err):
    return f"PDF exceeds the {MAX_PDF_MB} MB upload limit.", 413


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
.wrap{max-width:1100px;margin:0 auto}
h1{margin:4px 0 18px;text-align:center;font-size:26px;color:#1f2937}
.grid{display:grid;gap:16px;grid-template-columns:repeat(2,minmax(0,1fr))}
.tile{display:flex;flex-direction:column;align-items:center;justify-content:center;min-height:150px;padding:20px 14px;border-radius:20px;text-decoration:none;color:#fff;font-weight:800;text-align:center;box-shadow:0 8px 20px rgba(0,0,0,.12);border:3px solid transparent;outline:none}
.tile:focus,.tile:hover{border-color:#111827}
.key-badge{display:inline-block;font-size:12px;font-weight:800;background:rgba(255,255,255,.25);padding:2px 8px;border-radius:999px;margin-bottom:8px}
.icon{font-size:38px;line-height:1;margin-bottom:10px}
.label{font-size:18px;line-height:1.25}
.t1{background:#2563eb}.t2{background:#059669}.t3{background:#7c3aed}.t4{background:#ea580c}
@media (max-width:360px){
  body{padding:8px}
  .grid{grid-template-columns:1fr;gap:8px}
  .tile{min-height:72px;padding:12px 10px;border-radius:12px;flex-direction:row;justify-content:flex-start;gap:10px;text-align:left}
  .key-badge,.icon{margin:0}.icon{font-size:24px}.label{font-size:15px}
}
@media (min-width:900px){
  body{padding:36px 24px}
  .grid{grid-template-columns:repeat(4,minmax(0,1fr));gap:22px}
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
    <a class="tile t3" href="/pdf-to-epub" accesskey="3" data-key="3"><span class="key-badge">3</span><span class="icon">📚</span><span class="label">PDF to EPUB</span></a>
    <a class="tile t4" href="/quiz" accesskey="4" data-key="4"><span class="key-badge">4</span><span class="icon">🎓</span><span class="label">Open Quiz</span></a>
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
# PDF TO EPUB (CHAPTER-AWARE, SAFE SHAPING)
# ============================================================

def clean_page_text(text: str) -> str:
    text = (text or "").replace("\u200b", "").replace("\ufeff", "")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_pdf_pages(pdf_bytes: bytes) -> list[str]:
    pages = []
    if fitz is not None:
        try:
            doc = fitz.open(stream=pdf_bytes, filetype="pdf")
            for page in doc:
                txt = clean_page_text(page.get_text("text") or "")
                if txt:
                    pages.append(txt)
            doc.close()
            if pages:
                return pages
        except Exception as exc:
            print("[PyMuPDF Fallback]", exc)

    reader = PdfReader(io.BytesIO(pdf_bytes))
    for page in reader.pages:
        txt = clean_page_text(page.extract_text() or "")
        if txt:
            pages.append(txt)
    return pages


def group_into_chapters(pages: list[str]) -> list[tuple[str, str]]:
    chapters = []
    current_title = "Front Matter"
    current_pages = []

    for idx, text in enumerate(pages, start=1):
        match = DISCOURSE_RE.search(text)
        if match and current_pages:
            chapters.append((current_title, "\n\n".join(current_pages)))
            current_title = match.group(0)
            current_pages = [text]
        else:
            if not chapters and not current_pages and idx == 1:
                current_title = "Front Matter"
            current_pages.append(text)

    if current_pages:
        chapters.append((current_title if chapters else "Page 1", "\n\n".join(current_pages)))

    # If no discourses were detected, keep per-page chapters for clean navigation
    if len(chapters) == 1 and chapters[0][0] == "Front Matter":
        return [(f"Page {i}", p) for i, p in enumerate(pages, start=1)]
    return chapters


def safe_epub_filename(name: str) -> str:
    stem = Path(name or "book").stem
    cleaned = re.sub(r"[^\w.\- ]+", "_", stem).strip(" ._") or "book"
    return f"{cleaned[:80]}.epub"


def build_epub_bytes(title: str, chapters: list[tuple[str, str]]) -> bytes:
    has_font = EPUB_FONT_PATH.exists()
    font_css = (
        '@font-face { font-family: "MalayalamBody"; src: url("../Fonts/NotoSansMalayalam-Regular.ttf") '
        'format("truetype"); font-weight: 400; font-style: normal; }\n'
        if has_font
        else ""
    )
    css = (
        font_css
        + 'html, body { margin:0; padding:0; font-family:"MalayalamBody","Noto Sans Malayalam","Manjari","Rachana",sans-serif; '
        + "line-height:1.7; text-align:left; hyphens:none; -webkit-hyphens:none; letter-spacing:0; word-spacing:normal; }\n"
        + "h2 { font-size:1.2em; margin:1.2em 0 0.6em; break-after:avoid; }\n"
        + "p { margin:0 0 0.9em; }\n"
    )

    manifest = [
        '<item id="css" href="Styles/malayalam.css" media-type="text/css"/>',
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
    ]
    if has_font:
        manifest.append('<item id="font-ml" href="Fonts/NotoSansMalayalam-Regular.ttf" media-type="font/ttf"/>')

    spine, nav_items, xhtml_docs = [], [], []
    for idx, (ctitle, body) in enumerate(chapters, start=1):
        cid = f"ch-{idx:03d}"
        manifest.append(f'<item id="{cid}" href="Text/{cid}.xhtml" media-type="application/xhtml+xml"/>')
        spine.append(f'<itemref idref="{cid}"/>')
        nav_items.append(f'<li><a href="Text/{cid}.xhtml">{html.escape(ctitle)}</a></li>')

        paras = [
            f"<p>{html.escape(' '.join(block.split()))}</p>"
            for block in re.split(r"\n{2,}", body)
            if block.strip()
        ] or ["<p></p>"]

        xhtml = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<!DOCTYPE html>\n'
            '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="ml" lang="ml">\n'
            f"<head><meta charset=\"utf-8\"/><title>{html.escape(ctitle)}</title>"
            '<link rel="stylesheet" href="../Styles/malayalam.css"/></head>\n'
            f"<body><section><h2>{html.escape(ctitle)}</h2>{''.join(paras)}</section></body></html>"
        )
        xhtml_docs.append((f"OEBPS/Text/{cid}.xhtml", xhtml))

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
        for path, content in xhtml_docs:
            zf.writestr(path, content, compress_type=zipfile.ZIP_DEFLATED)
    buf.seek(0)
    return buf.getvalue()


@app.route("/pdf-to-epub", methods=["GET", "POST"])
def pdf_to_epub():
    if request.method == "POST":
        upload = request.files.get("pdf_file")
        if not upload or not upload.filename.lower().endswith(".pdf"):
            return "Please upload a valid PDF file.", 400

        pdf_bytes = upload.read()
        pages = extract_pdf_pages(pdf_bytes)
        if not pages:
            return "No extractable text found in this PDF (scanned PDFs need OCR first).", 400

        chapters = group_into_chapters(pages)
        title = Path(upload.filename).stem
        epub_bytes = build_epub_bytes(title, chapters)
        return send_file(
            io.BytesIO(epub_bytes),
            mimetype="application/epub+zip",
            as_attachment=True,
            download_name=safe_epub_filename(upload.filename),
        )

    return f"""<!DOCTYPE html>
<html><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>PDF to EPUB</title>
<style>body{{font-family:system-ui,sans-serif;background:#f5f7fb;padding:16px}}.box{{max-width:480px;margin:auto;background:#fff;padding:22px;border-radius:16px;box-shadow:0 4px 14px rgba(0,0,0,.06)}}a{{display:inline-block;margin-bottom:12px;color:#2563eb;text-decoration:none;font-weight:700}}button{{width:100%;padding:12px;border:0;border-radius:10px;background:#7c3aed;color:#fff;font-weight:700;margin-top:12px;font-size:15px}}.hint{{color:#6b7280;font-size:13px;margin-top:10px}}</style></head>
<body><div class="box"><a href="/">Home</a><h2>PDF to EPUB</h2>
<form method="post" enctype="multipart/form-data">
  <input type="file" name="pdf_file" accept="application/pdf" required>
  <button type="submit">Convert &amp; Download EPUB</button>
</form><div class="hint">Max size: {MAX_PDF_MB} MB. Auto-splits Discourse chapters when present.</div></div></body></html>"""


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
                "reply_markup": {
                    "inline_keyboard": [
                        [{"text": "🎓 Open Quiz", "web_app": {"url": WEBAPP_QUIZ_URL}}]
                    ]
                },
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


# ============================================================
# QUIZ ROUTE
# ============================================================

@app.route("/quiz")
@app.route("/quiz/test/<path:test_id>")
def quiz_app(test_id=None):
    config_json = json.dumps({
        "apiKey": os.environ.get("FIREBASE_WEB_API_KEY", ""),
        "authDomain": os.environ.get("FIREBASE_WEB_AUTH_DOMAIN", ""),
        "projectId": os.environ.get("FIREBASE_PROJECT_ID", ""),
        "storageBucket": os.environ.get("FIREBASE_STORAGE_BUCKET", ""),
        "messagingSenderId": os.environ.get("FIREBASE_MESSAGING_SENDER_ID", ""),
        "appId": os.environ.get("FIREBASE_WEB_APP_ID", ""),
    })
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CA Blockbuster Quiz</title>
<script src="https://www.gstatic.com/firebasejs/11.10.0/firebase-app-compat.js"></script>
<script src="https://www.gstatic.com/firebasejs/11.10.0/firebase-auth-compat.js"></script>
<script src="https://www.gstatic.com/firebasejs/11.10.0/firebase-firestore-compat.js"></script>
</head>
<body style="font-family:system-ui,sans-serif;padding:24px;text-align:center">
  <a href="/" style="display:inline-block;margin-bottom:16px">Home</a>
  <h2>CA Blockbuster Quiz</h2>
  <script>window.__FIREBASE_CONFIG__ = {config_json};</script>
</body></html>"""


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    app.run(host="0.0.0.0", port=port)
