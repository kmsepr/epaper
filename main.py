import os
import time
import feedparser
import threading
import requests
import re
import shutil
import random
from datetime import datetime
from flask import Flask, request, jsonify, make_response
from bs4 import BeautifulSoup
import xml.etree.ElementTree as ET
import json
from gtts import gTTS

import firebase_admin
from firebase_admin import credentials, firestore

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

AUDIO_FOLDER = "static/audio"
XML_FOLDER = "telegram_xml"
ARCHIVE_FOLDER = "archive"

TELEGRAM_CHANNELS = {
    "Pathravarthakal": "https://t.me/s/Pathravarthakal",
    "DailyCa": "https://t.me/s/DailyCAMalayalam",
}

os.makedirs(AUDIO_FOLDER, exist_ok=True)
os.makedirs(XML_FOLDER, exist_ok=True)
os.makedirs(ARCHIVE_FOLDER, exist_ok=True)

# ============================================================
# TELEGRAM FEED
# ============================================================

def archive_feed(xml_path):
    try:
        if not os.path.exists(xml_path):
            return
        month_folder = datetime.now().strftime("%Y-%m")
        archive_dir = os.path.join(ARCHIVE_FOLDER, month_folder)
        os.makedirs(archive_dir, exist_ok=True)
        archive_path = os.path.join(archive_dir, os.path.basename(xml_path))
        shutil.copy2(xml_path, archive_path)
        print("[Feed Archived]", archive_path)
    except Exception as e:
        print("[Archive Error]", e)

def fetch_telegram_xml(name, url):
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
        archive_feed(xml_path)
        print("[Feed Updated]", name)
    except Exception as e:
        print("[Telegram Error]", name, e)

def telegram_updater():
    while True:
        for name, url in TELEGRAM_CHANNELS.items():
            fetch_telegram_xml(name, url)
        time.sleep(600)

# ============================================================
# AUDIO
# ============================================================

def generate_audio_from_feed(channel_name):
    path = os.path.join(XML_FOLDER, f"{channel_name}.xml")
    if not os.path.exists(path):
        fetch_telegram_xml(channel_name, TELEGRAM_CHANNELS[channel_name])

    feed = feedparser.parse(path)
    entries = list(feed.entries)[-25:]
    full_text = "ഇന്നത്തെ പ്രധാന വാർത്തകൾ.\n\n"

    for entry in entries:
        text = entry.get("description", "")
        text = re.sub(r"[\U0001F300-\U0001FAFF\U0001F600-\U0001F64F\u2600-\u27BF\uFE0F\u200D]", " ", text)
        text = re.sub(r"#\w+|http\S+|@\w+", "", text)
        text = re.sub(r"(join\s*@\w+.*)$", "", text, flags=re.IGNORECASE)
        text = re.sub(r"[!?:;]+", ". ", text)
        text = re.sub(r"[\"'(){}\[\]<>]", " ", text)
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) < 5:
            text = entry.get("title", "")
        if text:
            full_text += text + ".\n\n"

    if len(full_text.strip()) < 10:
        full_text = "ഇന്ന് വാർത്തകൾ ലഭ്യമല്ല."

    try:
        output_path = os.path.join(AUDIO_FOLDER, f"{channel_name}.mp3")
        gTTS(full_text, lang="ml").save(output_path)
        print("[Audio Updated]", channel_name)
    except Exception as e:
        print("[TTS Error]", e)

def audio_updater():
    while True:
        for name in TELEGRAM_CHANNELS:
            generate_audio_from_feed(name)
        time.sleep(600)

# ============================================================
# TELEGRAM PAGES
# ============================================================

@app.route("/telegram/<channel_name>")
def telegram_html(channel_name):
    if channel_name not in TELEGRAM_CHANNELS:
        return "Invalid channel", 404

    path = os.path.join(XML_FOLDER, f"{channel_name}.xml")
    if request.args.get("refresh") == "1":
        fetch_telegram_xml(channel_name, TELEGRAM_CHANNELS[channel_name])
    if not os.path.exists(path):
        fetch_telegram_xml(channel_name, TELEGRAM_CHANNELS[channel_name])

    feed = feedparser.parse(path)
    posts = ""
    for entry in list(feed.entries)[::-1][:50]:
        posts += f"<div class='post-card'><p>{entry.get('description','')}</p></div>"

    return f"""
<!DOCTYPE html>
<html>
<head>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{{font-family:system-ui;background:#f5f7fb;margin:0;padding:16px}}
.header{{display:flex;justify-content:space-between;align-items:center;margin-bottom:16px}}
.btn{{background:linear-gradient(135deg,#00695c,#004d40);color:white;padding:10px 14px;border-radius:12px;text-decoration:none;font-weight:600;box-shadow:0 4px 10px rgba(0,105,92,.3)}}
.post-card{{background:white;padding:14px;border-radius:14px;margin-bottom:12px;box-shadow:0 2px 8px rgba(0,0,0,.05)}}
</style>
</head>
<body>
<div class="header"><h2>{channel_name}</h2><a class="btn" href="?refresh=1">🔄 Refresh</a></div>
{posts}
</body>
</html>
"""

# ============================================================
# ARCHIVES
# ============================================================

@app.route("/archives")
def archives():
    months = sorted(os.listdir(ARCHIVE_FOLDER), reverse=True) if os.path.exists(ARCHIVE_FOLDER) else []
    html = """<!DOCTYPE html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">
    <style>body{font-family:system-ui;padding:16px;background:#f5f7fb}.card{background:white;padding:16px;border-radius:16px;margin-bottom:16px;box-shadow:0 4px 12px rgba(0,0,0,.05)}.file{display:block;padding:10px;margin-top:8px;background:#e3f2fd;border-radius:10px;text-decoration:none;color:#1565c0;font-weight:500}</style></head><body><h2>📦 Feed Archives</h2>"""
    if not months:
        html += "<p>No archives found.</p>"
    for month in months:
        month_path = os.path.join(ARCHIVE_FOLDER, month)
        if not os.path.isdir(month_path):
            continue
        html += f"<div class='card'><h3>{month}</h3>"
        for filename in os.listdir(month_path):
            html += f"<a class='file' href='/archive/{month}/{filename}'>{filename}</a>"
        html += "</div>"
    html += "</body></html>"
    return html

@app.route("/archive/<month>/<filename>")
def archive_file(month, filename):
    archive_path = os.path.join(ARCHIVE_FOLDER, month, filename)
    if not os.path.exists(archive_path):
        return "Archive not found", 404
    feed = feedparser.parse(archive_path)
    posts = ""
    for entry in list(feed.entries)[::-1][:100]:
        posts += f"<div class='post'><h3>{entry.get('title','')}</h3><p>{entry.get('description','')}</p><a href='{entry.get('link','#')}' target='_blank'>Open Source</a></div>"
    return f"""<!DOCTYPE html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">
    <style>body{{font-family:system-ui;padding:16px;background:#f5f7fb}}.post{{background:white;padding:16px;border-radius:16px;margin-bottom:16px;box-shadow:0 4px 12px rgba(0,0,0,.05)}}</style></head><body><h2>📦 Archive Feed</h2>{posts}</body></html>"""

# ============================================================
# HOME
# ============================================================

@app.route("/")
def home():
    return """
<!DOCTYPE html>
<html>
<head>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{font-family:system-ui;background:linear-gradient(135deg,#667eea,#764ba2);margin:0;padding:20px;color:#333;text-align:center}
h1{color:white;font-size:28px;margin-bottom:20px}
.section{color:white;font-weight:700;margin:20px 0 10px;font-size:14px;letter-spacing:.5px}
.grid{display:grid;grid-template-columns:repeat(2,1fr);gap:14px}
.btn{display:flex;flex-direction:column;align-items:center;justify-content:center;padding:20px;font-size:16px;font-weight:700;text-decoration:none;border-radius:18px;background:white;box-shadow:0 8px 20px rgba(0,0,0,.15);transition:.2s}
.btn:active{transform:scale(.97)}
.icon{font-size:28px;margin-bottom:6px}
.audio{color:#1565c0}
.feed{color:#2e7d32}
.archive{color:#ef6c00}
</style>
</head>
<body>
<h1>📰 വാർത്തകൾ</h1>
<div class="section">🎧 AUDIO</div>
<div class="grid">
<a class="btn audio" href="/static/audio/Pathravarthakal.mp3"><div class="icon">🎙️</div>Pathravarthakal</a>
<a class="btn audio" href="/static/audio/DailyCa.mp3"><div class="icon">🎙️</div>Daily CA</a>
</div>
<div class="section">📰 NEWS FEEDS</div>
<div class="grid">
<a class="btn feed" href="/telegram/Pathravarthakal"><div class="icon">📰</div>Pathravarthakal</a>
<a class="btn feed" href="/telegram/DailyCa"><div class="icon">📰</div>Daily CA</a>
</div>
<div class="section">📦 ARCHIVES</div>
<a class="btn archive" href="/archives"><div class="icon">📦</div>Feed Archives</a>
</body>
</html>
"""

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
        "appId": os.environ.get("FIREBASE_WEB_APP_ID", "")
    }

    config_json = json.dumps(firebase_web_config)

    html = r"""
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>CA Blockbuster</title>

<script src="https://www.gstatic.com/firebasejs/11.10.0/firebase-app-compat.js"></script>
<script src="https://www.gstatic.com/firebasejs/11.10.0/firebase-auth-compat.js"></script>
<script src="https://www.gstatic.com/firebasejs/11.10.0/firebase-firestore-compat.js"></script>

<style>
*{box-sizing:border-box}
:root{
  --bg:#f7f7fb;
  --bg2:#eef2ff;
  --panel:#ffffff;
  --text:#151522;
  --muted:#716f80;
  --line:#e9e3f7;
  --purple:#6756e8;
  --purple2:#7a49ad;
  --soft:#eee7ff;
  --shadow:0 12px 35px rgba(86,65,180,.10);
}
body.dark{
  --bg:#0d1020;
  --bg2:#16172b;
  --panel:#191c2d;
  --text:#f6f5fb;
  --muted:#a9a7b8;
  --line:#2b2e42;
  --soft:#292342;
  --shadow:0 12px 35px rgba(0,0,0,.28);
}
body{
  font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Arial,sans-serif;
  background:linear-gradient(135deg,var(--bg2),var(--bg));
  margin:0;
  color:var(--text);
  min-height:100vh;
}
button,input,textarea,select{font:inherit}
button{cursor:pointer}
.hidden{display:none!important}

.container{max-width:1180px;margin:auto;padding:18px}
.header{
  background:var(--panel);
  border:1px solid var(--line);
  border-radius:24px;
  padding:13px 18px;
  display:flex;
  align-items:center;
  justify-content:space-between;
  box-shadow:var(--shadow);
  position:sticky;
  top:10px;
  z-index:20;
}
.brand{display:flex;align-items:center;gap:12px;min-width:220px}
.brandIcon{
  width:42px;height:42px;border-radius:14px;
  display:flex;align-items:center;justify-content:center;
  background:linear-gradient(135deg,#7659f3,#25a9d8);
  color:white;font-size:20px;
}
.brand h1{margin:0;font-size:16px;line-height:1.1}
.brand p{margin:3px 0 0;font-size:10px;color:var(--muted);letter-spacing:.5px}
.headerRight{display:flex;align-items:center;gap:12px}
.nav{display:flex;align-items:center;gap:10px}
.navBtn{
  border:1px solid var(--line);background:var(--panel);color:var(--text);
  padding:8px 12px;border-radius:14px;font-size:13px;font-weight:700;
  display:flex;align-items:center;justify-content:center;transition:.15s;
}
.navBtn:hover,.navBtn.active{background:var(--soft);color:var(--purple);border-color:#ded3ff}

.infoIconBtn,.adminIconBtn{
  border:1px solid var(--line);background:var(--panel);color:var(--purple);
  width:38px;height:38px;border-radius:50%;font-size:16px;font-weight:800;
  display:flex;align-items:center;justify-content:center;cursor:pointer;
  transition:.15s;box-shadow:var(--shadow);text-decoration:none;
}
.infoIconBtn:hover,.adminIconBtn:hover{background:var(--soft);border-color:#ded3ff}

.userChip{
  display:flex;align-items:center;gap:8px;
  background:var(--soft);border:1px solid #ded3ff;
  border-radius:22px;padding:4px 8px 4px 4px;
  cursor:pointer;color:var(--text);
}
.userChip:hover{filter:brightness(.98)}
.userAvatar{
  width:32px;height:32px;border-radius:50%;
  background:linear-gradient(135deg,#7259e8,#1aa8d6);
  color:white;display:flex;align-items:center;justify-content:center;
  font-weight:800;overflow:hidden;font-size:12px;
}
.userAvatar img{width:100%;height:100%;object-fit:cover}

.page{padding:28px 6px}
.topLine{display:flex;align-items:center;justify-content:space-between;gap:15px;margin-bottom:20px}
.search{
  max-width:420px;flex:1;position:relative;
}
.search input{
  width:100%;border:1px solid var(--line);background:var(--panel);
  color:var(--text);border-radius:16px;padding:14px 16px 14px 42px;
  outline:none;box-shadow:var(--shadow);
}
.search span{position:absolute;left:15px;top:12px;color:#999;font-size:20px}
.quizCount{color:var(--muted);font-size:14px;white-space:nowrap}

.modalOverlay{
  position:fixed;top:0;left:0;width:100%;height:100%;
  background:rgba(0,0,0,0.5);display:flex;align-items:center;justify-content:center;
  z-index:100;padding:20px;backdrop-filter:blur(4px);
}
.modalBox{
  background:var(--panel);border:1px solid var(--line);
  border-radius:24px;padding:24px;max-width:650px;width:100%;
  box-shadow:0 20px 40px rgba(0,0,0,0.2);animation:modalPopup .2s ease-out;
}
@keyframes modalPopup{
  from{transform:scale(.95);opacity:0}
  to{transform:scale(1);opacity:1}
}
.modalHeader{
  display:flex;align-items:center;justify-content:space-between;margin-bottom:14px;
}
.modalHeader h3{margin:0;font-size:18px;color:var(--purple);display:flex;align-items:center;gap:8px}
.modalCloseBtn{
  background:var(--bg2);border:0;border-radius:50%;width:32px;height:32px;
  font-weight:800;cursor:pointer;color:var(--text);display:flex;align-items:center;justify-content:center;
}
.modalBody{color:var(--muted);font-size:14px;line-height:1.6}
.modalBody ul{margin:0;padding-left:20px}
.modalBody li{margin-bottom:8px}

.quizList{display:flex;flex-direction:column;gap:15px}
.quizCard{
  background:var(--panel);
  border:1px solid var(--line);
  border-radius:22px;
  padding:20px 18px;
  display:flex;
  align-items:center;
  gap:18px;
  box-shadow:var(--shadow);
  transition:.18s;
}
.quizCard:hover{transform:translateY(-2px)}
.quizNumber{
  width:72px;height:72px;border-radius:18px;
  background:linear-gradient(135deg,#6754e7,#15a8d4);
  color:white;display:flex;align-items:center;justify-content:center;
  font-size:22px;font-weight:800;flex:0 0 auto;
}
.quizMain{min-width:0;flex:1}
.quizTitleLine{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.quizTitle{font-size:18px;font-weight:800;color:var(--text)}
.statusPill{
  padding:5px 10px;border-radius:999px;
  background:#eee2ff;color:#6234bd;font-size:11px;font-weight:800;
}
.statusPill.completed{
  background:#e7f8ed;color:#145c31;
}
.statusPill.comingsoon{
  background:#fff3cd;color:#856404;
}
.quizDesc{color:var(--muted);font-size:14px;margin-top:8px}
.quizMeta{display:flex;gap:17px;flex-wrap:wrap;margin-top:12px;color:#49445b;font-size:12px;font-weight:700}
body.dark .quizMeta{color:#c0bdce}
.quizActions{display:flex;align-items:center;gap:10px}
.startBtn{
  border:0;border-radius:20px;padding:11px 17px;
  background:#eee3ff;color:#6332c3;font-weight:800;
}
.startBtn:hover{filter:brightness(.96)}
.startBtn.disabled{
  background:#e2dfed;color:#9e9ab8;cursor:not-allowed;
}
.shareBtn{
  border:1px solid var(--line);border-radius:50%;width:42px;height:42px;
  background:var(--panel);color:var(--text);display:flex;align-items:center;justify-content:center;
  font-size:16px;transition:.15s;
}
.shareBtn:hover{background:var(--soft);color:var(--purple);border-color:#ded3ff}
.empty{padding:30px;text-align:center;background:var(--panel);border-radius:18px;color:var(--muted)}

.tabsContainer{
  display:flex;
  gap:8px;
  margin-bottom:25px;
  background:var(--panel);
  border:1px solid var(--line);
  padding:6px;
  border-radius:20px;
  box-shadow:var(--shadow);
  overflow-x:auto;
}
.tabBtn{
  flex:1;
  padding:12px 16px;
  border:0;
  background:transparent;
  color:var(--muted);
  font-weight:800;
  font-size:14px;
  border-radius:14px;
  transition:.15s;
  white-space:nowrap;
  text-align:center;
}
.tabBtn:hover{color:var(--purple);background:var(--bg2)}
.tabBtn.active{
  background:linear-gradient(135deg,#6754e7,#15a8d4);
  color:white;
  box-shadow:0 4px 15px rgba(103,84,232,0.3);
}

.sectionHeading{
  font-size:18px;
  font-weight:800;
  color:var(--text);
  margin:25px 0 15px 0;
  display:flex;
  align-items:center;
  gap:8px;
}

.profileScreen,.adminScreen{max-width:800px;margin:auto;padding:24px 0}
.profileCard,.adminCard{
  background:var(--panel);
  border:1px solid var(--line);
  border-radius:24px;
  padding:30px;
  box-shadow:var(--shadow);
  display:flex;
  flex-direction:column;
  gap:20px;
}
.profileHeaderInfo{
  display:flex;
  align-items:center;
  gap:20px;
}
.profileBigAvatar{
  width:72px;height:72px;border-radius:50%;
  background:linear-gradient(135deg,#7259e8,#1aa8d6);
  color:white;display:flex;align-items:center;justify-content:center;
  font-size:28px;font-weight:900;overflow:hidden;
}
.profileBigAvatar img{width:100%;height:100%;object-fit:cover}
.profileMetaDetails h2{margin:0 0 4px 0;font-size:20px}
.profileMetaDetails p{margin:0;color:var(--muted);font-size:13px}
.profileSettingsList{
  display:flex;
  flex-direction:column;
  gap:12px;
}
.settingRow{
  display:flex;
  justify-content:space-between;
  align-items:center;
  background:var(--bg2);
  padding:16px 20px;
  border-radius:16px;
  font-weight:700;
  font-size:14px;
}
.settingRow button{
  border:0;
  border-radius:12px;
  padding:10px 16px;
  font-weight:800;
  font-size:13px;
}
.themeToggleBtn{
  background:var(--panel);
  color:var(--text);
  border:1px solid var(--line)!important;
}
.logoutActionBtn{
  background:#fff0f2;
  color:#d84f62;
}

.formGroup{display:flex;flex-direction:column;gap:6px}
.formGroup label{font-size:13px;font-weight:700;color:var(--muted)}
.formControl{
  width:100%;border:1px solid var(--line);background:var(--bg2);
  color:var(--text);border-radius:14px;padding:12px 14px;outline:none;
}
.formControl:focus{border-color:var(--purple)}
.submitBtn{
  border:0;border-radius:14px;padding:14px;background:linear-gradient(135deg,#6755e8,#7047aa);
  color:white;font-weight:800;margin-top:10px;
}

.visitor{
  margin-top:18px;text-align:center;color:var(--muted);font-size:13px;
}
.visitor b{color:var(--text)}

.quizScreen,.resultScreen{max-width:1180px;margin:auto;padding:24px 0}
.backBtn{
  border:0;background:var(--panel);color:var(--text);
  padding:10px 14px;border-radius:13px;border:1px solid var(--line);
}
.card{
  background:var(--panel);border:1px solid var(--line);
  border-radius:20px;padding:20px;box-shadow:var(--shadow);
}
.question{font-size:20px;font-weight:800;line-height:1.5}
.option{
  background:var(--panel);border:2px solid var(--line);color:var(--text);
  padding:15px;margin:11px 0;border-radius:14px;cursor:pointer;
}
.option.correct{background:#e7f8ed;border-color:#3bad69;color:#145c31}
.option.wrong{background:#ffe8eb;border-color:#df596a;color:#842b38}
body.dark .option.correct{background:#183b29;color:#9ce8b6}
body.dark .option.wrong{background:#45262c;color:#ffabb5}
.quizTop{display:flex;justify-content:space-between;align-items:center;margin-bottom:15px}
.timer{font-weight:800;color:#e45769}
.nextBtn{
  border:0;border-radius:13px;padding:12px 18px;
  background:linear-gradient(135deg,#6655e8,#7047aa);color:white;font-weight:800;
}

.resultHero{text-align:center}
.score{font-size:52px;font-weight:900;color:var(--purple)}
.resultGrid{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:18px 0}
.resultStat{background:var(--bg2);border-radius:14px;padding:14px;text-align:center}
.resultStat .v{font-size:22px;font-weight:900}
.resultStat .l{font-size:10px;color:var(--muted);margin-top:3px}
.reviewItem{padding:12px;border-radius:14px;margin:9px 0;background:var(--bg2)}
.reviewItem.correct{border-left:5px solid #3bb76e}
.reviewItem.wrong{border-left:5px solid #e85e6e}

.loginPage{
  min-height:100vh;display:flex;align-items:center;justify-content:center;
  padding:20px;
  background:linear-gradient(135deg,#e9e7ff,#f8f8fc);
}
.loginBox{
  width:100%;max-width:500px;background:white;border-radius:24px;
  overflow:hidden;border:1px solid #ddd8f0;box-shadow:0 18px 50px rgba(72,55,145,.18);
}
.loginHead{
  padding:28px 20px 18px;text-align:center;
  background:linear-gradient(135deg,#6675e7,#7848a8);color:white;
}
.loginLogo{
  width:50px;height:50px;border-radius:50%;margin:auto auto 12px;
  background:rgba(255,255,255,.18);display:flex;align-items:center;justify-content:center;
  font-size:24px;
}
.loginHead h1{font-size:23px;margin:0 0 4px}
.loginHead p{margin:0;font-size:14px;opacity:.9}
.loginBody{padding:22px}
.google{
  width:100%;border:1px solid #ddd;border-radius:12px;
  padding:14px;background:white;color:#222;font-weight:600;
  display:flex;align-items:center;justify-content:center;gap:10px;
  font-size:15px;
}
.google:hover{background:#f8f9fa}
.google svg{width:20px;height:20px}
.loginError{background:#fff0f2;color:#a32e40;padding:10px;border-radius:10px;font-size:12px;margin-bottom:12px}
.loading{text-align:center;color:#777;padding:30px}

@media(max-width:800px){
  .brand{min-width:0;flex:1}
  .userName{display:none}
}
@media(max-width:650px){
  .container{padding:10px}
  .header{position:relative;top:0;padding:10px 12px}
  .topLine{align-items:stretch;flex-direction:column}
  .search{max-width:none}
  .quizCard{align-items:flex-start}
  .quizNumber{width:58px;height:58px;font-size:18px}
  .quizTitle{font-size:16px}
  .quizDesc{font-size:12px}
  .quizActions{flex-direction:column}
  .startBtn{padding:9px 14px}
  .resultGrid{grid-template-columns:repeat(2,1fr)}
}
@media(max-width:430px){
  .quizCard{display:grid;grid-template-columns:58px 1fr}
  .quizActions{grid-column:1 / -1;flex-direction:row;justify-content:flex-end}
}
</style>
</head>

<body>

<div id="loginPage" class="loginPage">
  <div class="loginBox">
    <div class="loginHead">
      <div class="loginLogo">🎓</div>
      <h1>CA Blockbuster</h1>
      <p>Welcome back</p>
    </div>
    <div class="loginBody">
      <div id="loginError" class="loginError hidden"></div>

      <button class="google" id="googleButton" type="button">
        <svg viewBox="0 0 24 24">
          <path fill="#4285F4" d="M23.745 12.27c0-.7-.06-1.4-.19-2.07H12v4.51h6.6c-.29 1.52-1.14 2.82-2.4 3.68v3.05h3.88c2.27-2.09 3.66-5.17 3.66-9.17z"/>
          <path fill="#34A853" d="M12 24c3.24 0 5.95-1.08 7.93-2.91l-3.88-3.05c-1.08.72-2.45 1.16-4.05 1.16-3.12 0-5.77-2.1-6.72-4.93H1.19v3.15C3.17 21.32 7.23 24 12 24z"/>
          <path fill="#FBBC05" d="M5.28 14.27c-.25-.72-.38-1.49-.38-2.27s.13-1.55.38-2.27V6.58H1.19C.43 8.1 0 9.8 0 12s.43 3.9 1.19 5.42l4.09-3.15z"/>
          <path fill="#EA4335" d="M12 4.75c1.77 0 3.35.61 4.6 1.8l3.42-3.42C17.95 1.19 15.24 0 12 0 7.23 0 3.17 2.68 1.19 6.58l4.09 3.15c.95-2.83 3.6-4.98 6.72-4.98z"/>
        </svg>
        Continue with Google
      </button>
    </div>
  </div>
</div>

<div id="appPage" class="hidden">
  <div class="container">

    <header class="header">
      <div class="brand">
        <div class="brandIcon">🎓</div>
      </div>

      <div class="headerRight">
        <nav class="nav">
          <button class="navBtn active" id="homeNav" type="button" title="Home">🏠</button>
        </nav>
        <button class="adminIconBtn" id="adminModalBtn" title="Admin Panel">⚙</button>
        <button class="infoIconBtn" id="infoModalBtn" title="Instructions to Candidates">ℹ</button>
        <div class="userChip" id="topProfileChip" title="Go to Profile">
          <div class="userAvatar" id="userAvatar">S</div>
        </div>
      </div>
    </header>

    <!-- Admin Modal -->
    <div id="adminModal" class="modalOverlay hidden">
      <div class="modalBox" style="max-width:650px; max-height:90vh; overflow-y:auto;">
        <div class="modalHeader">
          <h3 id="adminModalTitle">⚙ Admin Panel</h3>
          <button class="modalCloseBtn" id="adminModalCloseBtn">✕</button>
        </div>
        <div class="modalBody">
          <!-- Admin Login View -->
          <div id="adminLoginSection">
            <p style="margin-bottom:15px;">Please enter the admin password to manage quizzes and notes.</p>
            <div class="formGroup" style="margin-bottom:12px;">
              <label>Admin Password</label>
              <input type="password" id="adminPasswordInput" class="formControl" placeholder="Enter password">
            </div>
            <div style="display:flex; align-items:center; gap:8px; margin-bottom:15px; font-size:13px;">
              <input type="checkbox" id="adminRememberMe" style="width:16px; height:16px;">
              <label for="adminRememberMe" style="cursor:pointer; margin:0;">Remember Me</label>
            </div>
            <button type="button" class="submitBtn" id="adminLoginSubmitBtn">Login</button>
          </div>

          <!-- Admin Dashboard View -->
          <div id="adminDashboardSection" class="hidden">
            <!-- Top Master Section Tabs -->
            <div class="tabsContainer" style="margin-bottom:15px;">
              <button class="tabBtn active" id="masterTabQuiz" onclick="switchMasterAdminTab('quiz')">📝 Quizzes</button>
              <button class="tabBtn" id="masterTabNotes" onclick="switchMasterAdminTab('notes')">📖 Notes</button>
            </div>

            <!-- ================= QUIZ ADMIN SECTION ================= -->
            <div id="adminQuizManagerSection">
              <div class="tabsContainer" style="margin-bottom:15px;">
                <button class="tabBtn active" onclick="switchAdminTab('daily')">Daily</button>
                <button class="tabBtn" onclick="switchAdminTab('monthly')">Monthly</button>
              </div>

              <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:15px;">
                <div style="font-weight:700;">Test Set:</div>
                <button type="button" class="navBtn" id="adminNewTestBtn" style="background:var(--purple); color:white; border:0;">+ New Test</button>
              </div>

              <div id="adminTestSelectorContainer" class="formGroup" style="margin-bottom:15px;">
                <select id="adminTestSelect" class="formControl">
                  <option value="">Select Test</option>
                </select>
              </div>

              <!-- Create / Edit Test Set Form -->
              <div id="adminTestFormContainer" class="hidden" style="background:var(--bg2); padding:16px; border-radius:16px; margin-bottom:20px;">
                <h4 id="adminTestFormHeading" style="margin:0 0 12px 0; color:var(--purple);">Create New Test Set</h4>
                <form id="adminTestSetForm" style="display:flex;flex-direction:column;gap:10px;">
                  <input type="hidden" id="adminEditOriginalTestId">
                  <div class="formGroup">
                    <label>Title (e.g., 2026 Sep 2)</label>
                    <input type="text" id="adminTestTitleInput" class="formControl" required placeholder="Title">
                  </div>
                  <div class="formGroup">
                    <label>Subtitle / Description (e.g., Aug 21&22 ca)</label>
                    <input type="text" id="adminTestSubtitleInput" class="formControl" placeholder="Subtitle">
                  </div>
                  <div class="formGroup">
                    <label>Topic / Category</label>
                    <select id="adminTestTopicInput" class="formControl">
                      <option value="daily">Daily</option>
                      <option value="monthly">Monthly</option>
                    </select>
                  </div>
                  <div style="display:flex; gap:10px; margin-top:5px;">
                    <button type="submit" class="submitBtn" style="flex:1; margin-top:0;">Save Changes</button>
                    <button type="button" class="submitBtn" id="adminCancelTestFormBtn" style="flex:1; margin-top:0; background:#716f80;">Cancel</button>
                  </div>
                </form>
              </div>

              <!-- Add/Edit Question Sub-Form Container (Displayed on Top) -->
              <div id="adminQuestionFormContainer" class="hidden" style="background:var(--bg2); padding:16px; border-radius:16px; margin-bottom:20px;">
                <h4 id="adminQuestionFormTitle" style="margin:0 0 10px 0; color:var(--purple);">Add Question</h4>
                <form id="adminQuestionForm" style="display:flex;flex-direction:column;gap:10px;">
                  <input type="hidden" id="adminEditQuestionId">
                  <div class="formGroup">
                    <label>Question Text</label>
                    <textarea id="adminQText" class="formControl" rows="2" required placeholder="Question..."></textarea>
                  </div>
                  <div class="formGroup">
                    <label>Option 0</label>
                    <input type="text" id="adminQOpt0" class="formControl" required>
                  </div>
                  <div class="formGroup">
                    <label>Option 1</label>
                    <input type="text" id="adminQOpt1" class="formControl" required>
                  </div>
                  <div class="formGroup">
                    <label>Option 2</label>
                    <input type="text" id="adminQOpt2" class="formControl" required>
                  </div>
                  <div class="formGroup">
                    <label>Option 3</label>
                    <input type="text" id="adminQOpt3" class="formControl" required>
                  </div>
                  <div class="formGroup">
                    <label>Correct Option Index</label>
                    <select id="adminQCorrectIndex" class="formControl">
                      <option value="0">Option 0</option>
                      <option value="1">Option 1</option>
                      <option value="2">Option 2</option>
                      <option value="3">Option 3</option>
                    </select>
                  </div>
                  <div class="formGroup">
                    <label>Explanation (Optional)</label>
                    <textarea id="adminQExplanation" class="formControl" rows="2" placeholder="Explanation..."></textarea>
                  </div>
                  <div style="display:flex; gap:10px;">
                    <button type="submit" class="submitBtn" style="flex:1; margin-top:0;">Save Question</button>
                    <button type="button" class="submitBtn" id="adminCancelQBtn" style="flex:1; margin-top:0; background:#716f80;">Cancel</button>
                  </div>
                </form>
              </div>

              <!-- Questions Manager Section -->
              <div id="adminQuestionsSection" class="hidden">
                <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:10px;">
                  <h4 style="margin:0;">Questions:</h4>
                  <div style="display:flex; gap:8px;">
                    <button type="button" class="navBtn" id="adminAddQuestionBtn" style="background:var(--purple); color:white; border:0;">Add Question</button>
                    <button type="button" class="navBtn" id="adminEditTestBtn" style="background:#ef6c00; color:white; border:0;">✏️ Edit Test</button>
                    <button type="button" class="navBtn" id="adminDeleteTestBtn" style="background:#d84f62; color:white; border:0;">🗑️ Delete Test</button>
                  </div>
                </div>

                <div id="adminQuestionsList" style="display:flex; flex-direction:column; gap:10px; max-height:350px; overflow-y:auto; padding-right:5px;">
                  <!-- Populated dynamically -->
                </div>
              </div>
            </div>

            <!-- ================= NOTES ADMIN SECTION ================= -->
            <div id="adminNotesManagerSection" class="hidden">
              <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:15px;">
                <h4 style="margin:0; color:var(--purple);">📖 Daily Notes Manager</h4>
                <button type="button" class="navBtn" id="adminNewNoteBtn" style="background:var(--purple); color:white; border:0;">+ New Note</button>
              </div>

              <!-- Add/Edit Note Form -->
              <div id="adminNoteFormContainer" class="hidden" style="background:var(--bg2); padding:16px; border-radius:16px; margin-bottom:20px;">
                <h4 id="adminNoteFormHeading" style="margin:0 0 12px 0; color:var(--purple);">Create New Note</h4>
                <form id="adminNoteForm" style="display:flex;flex-direction:column;gap:10px;">
                  <input type="hidden" id="adminNoteId">
                  <div class="formGroup">
                    <label>Date String (yyyy-MM-dd)</label>
                    <input type="text" id="adminNoteDateString" class="formControl" required placeholder="e.g. 2026-09-04">
                  </div>
                  <div class="formGroup">
                    <label>Title</label>
                    <input type="text" id="adminNoteTitle" class="formControl" required placeholder="Note Title">
                  </div>
                  <div class="formGroup">
                    <label>Content / Body</label>
                    <textarea id="adminNoteContent" class="formControl" rows="4" required placeholder="Note contents..."></textarea>
                  </div>
                  <div class="formGroup">
                    <label>Category</label>
                    <input type="text" id="adminNoteCategory" class="formControl" value="General">
                  </div>
                  <div style="display:flex; gap:10px; margin-top:5px;">
                    <button type="submit" class="submitBtn" style="flex:1; margin-top:0;">Save Note</button>
                    <button type="button" class="submitBtn" id="adminCancelNoteBtn" style="flex:1; margin-top:0; background:#716f80;">Cancel</button>
                  </div>
                </form>
              </div>

              <!-- Notes List -->
              <div id="adminNotesList" style="display:flex; flex-direction:column; gap:10px; max-height:400px; overflow-y:auto; padding-right:5px;">
                <div class="loading">Loading notes...</div>
              </div>
            </div>

          </div>
        </div>
      </div>
    </div>

    <div id="instructionsModal" class="modalOverlay hidden">
      <div class="modalBox">
        <div class="modalHeader">
          <h3>📌 Instruction to Candidates</h3>
          <button class="modalCloseBtn" id="modalCloseBtn">✕</button>
        </div>
        <div class="modalBody">
          <ul>
            <li>All questions must be answered completely before submitting the quiz.</li>
            <li>Quizzes are timed at <b>30 seconds per question</b> (e.g., 5 minutes for 10 questions).</li>
            <li>Quizzes marked as <b>"Preparing"</b> are currently being updated by the admin and will unlock once fully compiled.</li>
            <li>Scores and points are added <b>only from fresh attempts on uncompleted tests ("Not started")</b>. Once marked as <b>"Completed"</b>, re-attempting practices questions without adding extra points.</li>
          </ul>
        </div>
      </div>
    </div>

    <main id="homePage" class="page">
      <div class="tabsContainer">
        <button class="tabBtn active" onclick="switchTab('daily')">⚡ Daily</button>
        <button class="tabBtn" onclick="switchTab('monthly')">📅 Monthly</button>
      </div>

      <div class="sectionHeading" id="quizListHeading">⚡ Daily CA Quizzes</div>
      <div class="topLine">
        <div class="search">
          <span>⌕</span>
          <input id="searchInput" type="search" placeholder="Search quizzes...">
        </div>
        <div class="quizCount" id="quizCount">0 quizzes</div>
      </div>

      <div id="quizList" class="quizList">
        <div class="loading">Loading quizzes...</div>
      </div>

      <div class="visitor" id="visitorCount">👥 Today: <b>0</b> visitors</div>
    </main>

    <section id="profilePage" class="profileScreen hidden">
      <div class="profileCard">
        <div class="profileHeaderInfo">
          <div class="profileBigAvatar" id="profileBigAvatar">S</div>
          <div class="profileMetaDetails">
            <h2 id="profileNameDisplay">Aspirant</h2>
            <p id="profileEmailDisplay">aspirant@example.com</p>
          </div>
        </div>
        <div class="profileSettingsList">
          <div class="settingRow">
            <span>Appearance (Dark Mode)</span>
            <button class="settingRowBtn themeToggleBtn" id="profileThemeToggle" type="button">☼ Toggle</button>
          </div>
          <div class="settingRow">
            <span>Account Session</span>
            <button class="settingRowBtn logoutActionBtn" id="profileLogoutBtn" type="button">Sign Out</button>
          </div>
        </div>
      </div>
    </section>

    <section id="quizPage" class="quizScreen hidden">
      <div class="quizTop">
        <button class="backBtn" id="quizBack">✕ Exit Quiz</button>
        <span class="timer" id="timer">⏱ 00:00</span>
      </div>
      <h2 id="testTitle"></h2>
      <div id="questionNumber" style="color:var(--muted);margin-bottom:12px"></div>
      <div class="card"><div id="questionText" class="question">Loading...</div></div>
      <div id="options"></div>
      <div id="explanationCard" class="card hidden"><b>Explanation</b><div id="explanation"></div></div>
      <div style="text-align:right;margin-top:12px">
        <button class="nextBtn" id="nextButton">Next →</button>
      </div>
    </section>

    <section id="resultPage" class="resultScreen hidden">
      <button class="backBtn" id="resultHome">← Back to quizzes</button>
      <div class="card" style="margin-top:15px">
        <div class="resultHero">
          <h2>🎉 Result</h2>
          <div id="scoreText" class="score">0 / 0</div>
          <div id="gradeText"></div>
        </div>
        <div class="resultGrid">
          <div class="resultStat"><div id="correctStat" class="v">0</div><div class="l">Correct</div></div>
          <div class="resultStat"><div id="wrongStat" class="v">0</div><div class="l">Wrong</div></div>
          <div class="resultStat"><div id="pointsStat" class="v">0</div><div class="l">Points</div></div>
          <div class="resultStat"><div id="accuracyStat" class="v">0%</div><div class="l">Accuracy</div></div>
        </div>
        <div id="performanceText" style="text-align:center;color:var(--muted)"></div>
        <div id="review" style="margin-top:15px"></div>
      </div>
    </section>

  </div>
</div>

<script>
"use strict";

const FIREBASE_CONFIG = __FIREBASE_CONFIG__;
let firebaseReady = false;

try{
  if(FIREBASE_CONFIG.apiKey && FIREBASE_CONFIG.projectId){
    firebase.initializeApp(FIREBASE_CONFIG);
    firebaseReady = true;
  }
}catch(e){
  console.error("Firebase initialization failed:",e);
}

const $ = id => document.getElementById(id);

let allTests = [];
let filteredTests = [];
let currentQuestions = [];
let selectedTest = null;
let currentQuestion = 0;
let score = 0;
let correctCount = 0;
let wrongCount = 0;
let questionResults = [];
let answered = false;
let timerSeconds = 0;
let elapsedSeconds = 0;
let timerInterval = null;
let currentTab = 'daily';

// Admin state variables
let adminTab = 'daily';
let selectedAdminTestId = '';
let masterAdminTab = 'quiz';

function getUserStorageKey(){
  const user = firebase.auth().currentUser;
  return user ? "ca_stats_" + user.uid : "ca_stats_guest";
}

function loadUserStats(){
  try{
    const raw = localStorage.getItem(getUserStorageKey());
    if(raw) return JSON.parse(raw);
  }catch(e){}
  return { attempts: [], bestStars: {}, bestScores: {} };
}

function saveUserStats(stats){
  try{
    localStorage.setItem(getUserStorageKey(), JSON.stringify(stats));
  }catch(e){}
}

function esc(value){
  return String(value ?? "")
    .replace(/&/g,"&amp;").replace(/</g,"&lt;")
    .replace(/>/g,"&gt;").replace(/"/g,"&quot;")
    .replace(/'/g,"&#039;");
}

async function apiGet(url){
  const response = await fetch(url,{headers:{Accept:"application/json"}});
  let data;
  try{data=await response.json();}
  catch(e){throw new Error("Server returned invalid JSON.");}
  if(!response.ok) throw new Error(data.error || "Server error: "+response.status);
  return data;
}

function showError(message){
  $("loginError").textContent = message;
  $("loginError").classList.remove("hidden");
}
function clearError(){ $("loginError").classList.add("hidden"); }

async function googleLogin(){
  clearError();
  if(!firebaseReady){showError("Firebase Authentication is not configured.");return;}

  try{
    const provider = new firebase.auth.GoogleAuthProvider();
    await firebase.auth().signInWithPopup(provider);
  }catch(error){
    showError(authError(error));
  }
}

function authError(error){
  const code=error && error.code ? error.code : "";
  const messages={
    "auth/popup-closed-by-user":"Google sign-in was cancelled.",
    "auth/popup-blocked":"Please allow pop-ups for Google sign-in.",
    "auth/too-many-requests":"Too many attempts. Please try again later."
  };
  return messages[code] || error.message || "Authentication failed.";
}

function updateUserUI(user){
  if(!user)return;
  const name = user.displayName || user.email?.split("@")[0] || "Aspirant";
  const email = user.email || "";

  $("profileNameDisplay").textContent = name;
  $("profileEmailDisplay").textContent = email;

  if(user.photoURL){
    $("userAvatar").innerHTML='<img src="'+esc(user.photoURL)+'" alt="">';
    $("profileBigAvatar").innerHTML='<img src="'+esc(user.photoURL)+'" alt="">';
  }else{
    $("userAvatar").textContent = name.charAt(0).toUpperCase();
    $("profileBigAvatar").textContent = name.charAt(0).toUpperCase();
  }
}

async function showApp(){
  $("loginPage").classList.add("hidden");
  $("appPage").classList.remove("hidden");
  loadVisitorCount();
  
  try{
    allTests = await apiGet("/quiz/api/tests");
    if(!Array.isArray(allTests)) throw new Error("Invalid test data.");
    
    const pathSegments = window.location.pathname.split('/');
    const directTestId = pathSegments[pathSegments.length - 2] === 'test' ? decodeURIComponent(pathSegments[pathSegments.length - 1]) : null;
    
    if(directTestId){
      const targetTest = allTests.find(t => t.id === directTestId);
      if(targetTest){
        startQuiz(targetTest);
        return;
      }
    }
    
    showHome();
    switchTab(currentTab);
  }catch(error){
    $("quizList").innerHTML='<div class="empty">'+esc(error.message)+'</div>';
  }
}

function showLogin(){
  $("appPage").classList.add("hidden");
  $("loginPage").classList.remove("hidden");
}

if(firebaseReady){
  firebase.auth().onAuthStateChanged(user=>{
    if(user){
      updateUserUI(user);
      showApp();
    }else{
      showLogin();
    }
  });
}else{
  showLogin();
  showError("Firebase Authentication is not configured. Add the Firebase Web environment variables in Koyeb.");
}

function renderTests(tests){
  filteredTests=tests;
  $("quizCount").textContent=tests.length+" quizzes";

  if(!tests.length){
    $("quizList").innerHTML='<div class="empty">No quizzes found for this tab.</div>';
    return;
  }

  const userStats = loadUserStats();
  const attemptedTestIds = new Set(Object.keys(userStats.bestScores || {}));

  $("quizList").innerHTML="";
  tests.forEach((test,index)=>{
    const card=document.createElement("div");
    card.className="quizCard";

    const number=String(index+1).padStart(2,"0");
    const title=test.title || test.id || "Quiz";
    const description=test.subtitle || "Self-paced MCQ practice with instant results after you submit.";
    const questions=Number(test.questionCount||0);
    const duration = Math.max(1, Math.ceil((questions * 30) / 60));
    const difficulty=test.difficulty || "Practice";
    const topicId=String(test.topicId || "").toLowerCase();
    const titleLower = title.toLowerCase();
    const subtitleLower = String(test.subtitle || "").toLowerCase();
    
    const isPyqOrMock = titleLower.includes("pyq") || subtitleLower.includes("pyq") || 
                       titleLower.includes("mock") || subtitleLower.includes("mock") || 
                       topicId.includes("pyq") || topicId.includes("mock");

    const isMonthly = topicId.includes("monthly") || titleLower.includes("monthly");
    const requiredThreshold = isMonthly ? 20 : 10;
    
    const isPreparing = !isPyqOrMock && (questions < requiredThreshold);
    const isCompleted = attemptedTestIds.has(test.id);
    const globalAttempts = Number(test.globalAttempts || 0);
    
    let statusBadgeHtml = '<span class="statusPill">Not started</span>';
    if(isPreparing){
      statusBadgeHtml = `<span class="statusPill comingsoon">Preparing (${questions}/${requiredThreshold} qns)</span>`;
    }else if(isCompleted){
      statusBadgeHtml = '<span class="statusPill completed">Completed ✓</span>';
    }

    card.innerHTML=
      '<div class="quizNumber">'+number+'</div>'+
      '<div class="quizMain">'+
        '<div class="quizTitleLine">'+
          '<div class="quizTitle">'+esc(title)+'</div>'+
          statusBadgeHtml+
        '</div>'+
        '<div class="quizDesc">'+esc(description)+'</div>'+
        '<div class="quizMeta">'+
          '<span>❓ '+questions+(isPyqOrMock ? ' questions' : ' / '+requiredThreshold+' questions')+'</span>'+
          '<span>👥 '+esc(difficulty)+'</span>'+
          '<span>⏱ '+duration+' min</span>'+
        '</div>'+
        '<div style="margin-top:8px;font-size:11px;font-weight:700;color:var(--purple);">🔥 '+globalAttempts+' '+(globalAttempts === 1 ? 'attempt' : 'attempts')+'</div>'+
      '</div>'+
      '<div class="quizActions">'+
        '<button class="shareBtn" title="Share Quiz">🔗</button>'+
        '<button class="startBtn '+(isPreparing ? 'disabled' : '')+'">'+(isPreparing ? 'Soon' : 'Start →')+'</button>'+
      '</div>';

    const startBtn = card.querySelector(".startBtn");
    if(isPreparing){
      startBtn.addEventListener("click",()=>{
        alert(`This quiz is currently being compiled (${questions} of ${requiredThreshold} questions added). Please check back when complete!`);
      });
    }else{
      startBtn.addEventListener("click",()=>startQuiz(test));
    }

    const uniqueTestUrl = window.location.origin + "/quiz/test/" + encodeURIComponent(test.id);
    card.querySelector(".shareBtn").addEventListener("click",()=>{
      const shareText = `Check out this quiz: ${title} - ${description} on CA Blockbuster!`;
      if(navigator.share){
        navigator.share({title: title, text: shareText, url: uniqueTestUrl}).catch(()=>{});
      }else{
        navigator.clipboard.writeText(uniqueTestUrl);
        alert("Unique quiz link copied to clipboard!");
      }
    });

    $("quizList").appendChild(card);
  });
}

$("searchInput").addEventListener("input",()=>{
  const q=$("searchInput").value.trim().toLowerCase();
  
  let baseTests = [];
  if(currentTab === 'daily'){
    baseTests = allTests.filter(t => !String(t.topicId||"").toLowerCase().includes('monthly'));
  } else if(currentTab === 'monthly'){
    baseTests = allTests.filter(t => {
      const tid = String(t.topicId || "").toLowerCase();
      const ttl = String(t.title || "").toLowerCase();
      const sub = String(t.subtitle || "").toLowerCase();
      return tid.includes('monthly') || ttl.includes('monthly') || sub.includes('monthly');
    });
  }

  const filtered=baseTests.filter(t=>
    String(t.title||"").toLowerCase().includes(q) ||
    String(t.subtitle||"").toLowerCase().includes(q) ||
    String(t.topicId||"").toLowerCase().includes(q)
  );
  
  renderTests(filtered);
});

function hidePages(){
  $("homePage").classList.add("hidden");
  $("profilePage").classList.add("hidden");
  $("quizPage").classList.add("hidden");
  $("resultPage").classList.add("hidden");
  
  $("homeNav").classList.remove("active");
}

function showHome(){
  clearInterval(timerInterval);
  hidePages();
  $("homePage").classList.remove("hidden");
  $("homeNav").classList.add("active");
  switchTab(currentTab);
}

function showProfile(){
  clearInterval(timerInterval);
  hidePages();
  $("profilePage").classList.remove("hidden");
}

function switchTab(tabKey){
  currentTab = tabKey;
  
  const buttons = document.querySelectorAll('.tabsContainer .tabBtn');
  buttons.forEach(btn => btn.classList.remove('active'));
  
  if(tabKey === 'daily'){
    buttons[0].classList.add('active');
    $("quizListHeading").textContent = "⚡ Daily CA Quizzes";
    renderTests(allTests.filter(t => !String(t.topicId||"").toLowerCase().includes('monthly')));
  } else if(tabKey === 'monthly'){
    buttons[1].classList.add('active');
    $("quizListHeading").textContent = "📅 Monthly Wise Quizzes";
    const monthlyTests = allTests.filter(t => {
      const tid = String(t.topicId || "").toLowerCase();
      const ttl = String(t.title || "").toLowerCase();
      const sub = String(t.subtitle || "").toLowerCase();
      return tid.includes('monthly') || ttl.includes('monthly') || sub.includes('monthly');
    });
    renderTests(monthlyTests);
  }
}

async function startQuiz(test){
  selectedTest=test;
  hidePages();
  $("quizPage").classList.remove("hidden");
  $("testTitle").textContent=test.title||test.id;
  $("questionText").textContent="Loading questions...";
  $("options").innerHTML="";

  try{
    currentQuestions=await apiGet("/quiz/api/questions/"+encodeURIComponent(test.id));
    if(!Array.isArray(currentQuestions)||!currentQuestions.length)
      throw new Error("No questions found.");

    currentQuestion=0;
    score=0;
    correctCount=0;
    wrongCount=0;
    questionResults=new Array(currentQuestions.length).fill(null);
    answered=false;

    const dynamicMinutes = (currentQuestions.length * 30) / 60;
    startTimer(dynamicMinutes);
    displayQuestion();
  }catch(error){
    $("questionText").textContent="";
    $("options").innerHTML='<div class="empty">'+esc(error.message)+'</div>';
  }
}

function displayQuestion(){
  const q=currentQuestions[currentQuestion];
  if(!q){finishQuiz();return;}

  answered = questionResults[currentQuestion] !== undefined && questionResults[currentQuestion] !== null;
  
  $("questionNumber").textContent="Question "+(currentQuestion+1)+" / "+currentQuestions.length;
  $("questionText").textContent=q.questionText||"";
  
  if(answered && questionResults[currentQuestion]){
    $("explanation").textContent=q.explanation || "";
    if(q.explanation) $("explanationCard").classList.remove("hidden");
    else $("explanationCard").classList.add("hidden");
  } else {
    $("explanationCard").classList.add("hidden");
  }

  $("nextButton").textContent=currentQuestion===currentQuestions.length-1?"Finish ✓":"Next →";

  const options=$("options");
  options.innerHTML="";
  [q.option0||"",q.option1||"",q.option2||"",q.option3||""].forEach((option,index)=>{
    const div=document.createElement("div");
    div.className="option";
    
    if(answered && questionResults[currentQuestion]){
      const res = questionResults[currentQuestion];
      if(index === res.correct) div.classList.add("correct");
      else if(index === res.selected && !res.isCorrect) div.classList.add("wrong");
    }

    div.textContent=option;
    div.addEventListener("click",()=>selectAnswer(index,div));
    options.appendChild(div);
  });
}

function selectAnswer(index,element){
  if(answered)return;
  answered=true;

  const q=currentQuestions[currentQuestion];
  const correct=Number(q.correctOptionIndex);
  const options=document.querySelectorAll(".option");
  const isCorrect=index===correct;

  if(isCorrect){
    element.classList.add("correct");
    correctCount++;
  }else{
    element.classList.add("wrong");
    wrongCount++;
    if(options[correct])options[correct].classList.add("correct");
  }

  questionResults[currentQuestion]={
    question:q.questionText||"",
    selected:index,
    correct:correct,
    isCorrect:isCorrect,
    explanation:q.explanation||"",
    selectedText:[q.option0,q.option1,q.option2,q.option3][index]||"",
    correctText:[q.option0,q.option1,q.option2,q.option3][correct]||""
  };

  if(q.explanation){
    $("explanation").textContent=q.explanation;
    $("explanationCard").classList.remove("hidden");
  }
}

function nextQuestion(){
  const q=currentQuestions[currentQuestion];
  if(!answered && (!questionResults[currentQuestion])) {
    alert("Please select an answer before proceeding.");
    return;
  }

  if(currentQuestion>=currentQuestions.length-1){
    const totalQ = currentQuestions.length;
    const answeredQ = questionResults.filter(r => r !== null && r !== undefined).length;
    
    if(answeredQ < totalQ){
      alert("You must answer all " + totalQ + " questions before finishing the test! You have answered " + answeredQ + " so far.");
      return;
    }
    
    finishQuiz();
    return;
  }
  currentQuestion++;
  displayQuestion();
}

function startTimer(minutes){
  clearInterval(timerInterval);
  const limit=Number(minutes)>0;
  timerSeconds=limit?Number(minutes)*60:0;
  elapsedSeconds=0;
  updateTimer();

  timerInterval=setInterval(()=>{
    elapsedSeconds++;
    if(limit){
      timerSeconds--;
      updateTimer();
      if(timerSeconds<=0){
        clearInterval(timerInterval);
        finishQuiz(true);
      }
    }else{
      timerSeconds++;
      updateTimer();
    }
  },1000);
}

function updateTimer(){
  const min=Math.floor(timerSeconds/60);
  const sec=timerSeconds%60;
  $("timer").textContent="⏱ "+String(min).padStart(2,"0")+":"+String(sec).padStart(2,"0");
}

function finishQuiz(timeExpired=false){
  clearInterval(timerInterval);
  const total=currentQuestions.length;
  if(!total)return;

  const answeredQ = questionResults.filter(r => r !== null && r !== undefined).length;
  if(answeredQ < total && !timeExpired) {
    alert("Cannot submit incomplete test. Please complete all questions.");
    return;
  }

  for(let i=0; i<total; i++){
    if(!questionResults[i]){
      const q = currentQuestions[i];
      questionResults[i] = {
        question: q.questionText || "",
        selected: null,
        correct: Number(q.correctOptionIndex),
        isCorrect: false,
        unanswered: true,
        explanation: q.explanation || "",
        selectedText: "Not started",
        correctText: [q.option0, q.option1, q.option2, q.option3][Number(q.correctOptionIndex)] || ""
      };
      wrongCount++;
    }
  }

  const accuracyPct = (correctCount / total) * 100;

  let starsEarned = 0;
  if(accuracyPct >= 90){
    starsEarned = 3;
  }else if(accuracyPct >= 60){
    starsEarned = 2;
  }else if(accuracyPct >= 40){
    starsEarned = 1;
  }

  const userStats = loadUserStats();
  const testId = selectedTest ? (selectedTest.id || "default") : "default";

  const alreadyCompleted = userStats.bestScores && userStats.bestScores[testId];

  if(!alreadyCompleted){
    if(!userStats.bestScores) userStats.bestScores = {};
    if(!userStats.bestStars) userStats.bestStars = {};

    userStats.bestScores[testId] = {
      correctCount,
      totalQuestions: total,
      accuracyPct,
      starsEarned,
      timestamp: Date.now()
    };
    userStats.bestStars[testId] = starsEarned;
    saveUserStats(userStats);
  }

  fetch("/quiz/api/attempt", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ testId: testId })
  }).catch(() => {});

  $("scoreText").textContent = correctCount + " / " + total;
  $("gradeText").textContent = starsEarned === 3 ? "⭐⭐⭐" : starsEarned === 2 ? "⭐⭐" : starsEarned === 1 ? "⭐" : "❌";
  $("correctStat").textContent = correctCount;
  $("wrongStat").textContent = wrongCount;
  $("pointsStat").textContent = correctCount * 10;
  $("accuracyStat").textContent = Math.round(accuracyPct) + "%";

  $("performanceText").innerHTML =
    "<b>" + Math.round(accuracyPct) + "% accuracy</b> • " +
    (alreadyCompleted ? "Re-attempt (Score locked to initial completion)" : "Completed for the first time");

  renderReview();
  hidePages();
  $("resultPage").classList.remove("hidden");
}

function renderReview(){
  const container=$("review");
  container.innerHTML="<h3>📋 Answer Review</h3>";

  questionResults.forEach((r,i)=>{
    if(!r)return;
    const cls=r.unanswered?"unanswered":(r.isCorrect?"correct":"wrong");
    const icon=r.unanswered?"🟡":(r.isCorrect?"✅":"❌");

    container.innerHTML+=
      '<div class="reviewItem '+cls+'">'+
      '<b>'+icon+' Q'+(i+1)+'. '+esc(r.question)+'</b>'+
      '<div style="font-size:12px;color:var(--muted);margin-top:5px">Your answer: '+esc(r.selectedText)+'</div>'+
      '<div style="font-size:12px;color:var(--muted);margin-top:3px">Correct answer: '+esc(r.correctText)+'</div>'+
      (r.explanation?'<div style="font-size:12px;color:var(--muted);margin-top:3px">💡 '+esc(r.explanation)+'</div>':'')+
      '</div>';
  });
}

async function loadVisitorCount(){
  try{
    const key="ca_blockbuster_visited_"+new Date().toISOString().slice(0,10);

    if(!localStorage.getItem(key)){
      const response=await fetch("/quiz/api/visit",{
        method:"POST",
        headers:{"Accept":"application/json"}
      });
      if(response.ok)localStorage.setItem(key,"1");
    }

    const data=await apiGet("/quiz/api/visitors");
    $("visitorCount").innerHTML="👥 Today: <b>"+Number(data.count||0)+"</b> visitors";
  }catch(error){
    console.error("[Visitor Counter]",error);
  }
}

// ============================================================
// ADMIN PANEL LOGIC
// ============================================================

let isAdminAuthenticated = false;

$("adminModalBtn").addEventListener("click", async ()=>{
  $("adminModal").classList.remove("hidden");
  try {
    const res = await apiGet("/quiz/api/admin/check");
    if(res.isAdmin){
      isAdminAuthenticated = true;
      $("adminLoginSection").classList.add("hidden");
      $("adminDashboardSection").classList.remove("hidden");
      loadAdminTests();
      if(masterAdminTab === 'notes') loadAdminNotes();
    } else {
      isAdminAuthenticated = false;
      $("adminLoginSection").classList.remove("hidden");
      $("adminDashboardSection").classList.add("hidden");
    }
  } catch(e) {
    $("adminLoginSection").classList.remove("hidden");
    $("adminDashboardSection").classList.add("hidden");
  }
});

$("adminModalCloseBtn").addEventListener("click",()=>{
  $("adminModal").classList.add("hidden");
});

$("adminModal").addEventListener("click",(e)=>{
  if(e.target === $("adminModal")){
    $("adminModal").classList.add("hidden");
  }
});

$("adminLoginSubmitBtn").addEventListener("click", async ()=>{
  const password = $("adminPasswordInput").value;
  const remember = $("adminRememberMe").checked;

  try {
    const res = await fetch("/quiz/api/admin/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password, remember })
    });
    const data = await res.json();
    if(res.ok && data.success){
      isAdminAuthenticated = true;
      $("adminPasswordInput").value = "";
      $("adminLoginSection").classList.add("hidden");
      $("adminDashboardSection").classList.remove("hidden");
      loadAdminTests();
    } else {
      alert(data.error || "Invalid password");
    }
  } catch(err) {
    alert("Authentication error: " + err.message);
  }
});

function switchMasterAdminTab(tab){
  masterAdminTab = tab;
  $("masterTabQuiz").classList.remove('active');
  $("masterTabNotes").classList.remove('active');
  if(tab === 'quiz'){
    $("masterTabQuiz").classList.add('active');
    $("adminQuizManagerSection").classList.remove('hidden');
    $("adminNotesManagerSection").classList.add('hidden');
    loadAdminTests();
  } else {
    $("masterTabNotes").classList.add('active');
    $("adminQuizManagerSection").classList.add('hidden');
    $("adminNotesManagerSection").classList.remove('hidden');
    loadAdminNotes();
  }
}

function switchAdminTab(tab){
  adminTab = tab;
  const buttons = document.querySelectorAll("#adminQuizManagerSection .tabsContainer .tabBtn");
  buttons.forEach(b => b.classList.remove('active'));
  if(tab === 'daily') buttons[0].classList.add('active');
  else if(tab === 'monthly') buttons[1].classList.add('active');

  selectedAdminTestId = '';
  $("adminTestFormContainer").classList.add("hidden");
  $("adminQuestionsSection").classList.add("hidden");
  $("adminQuestionFormContainer").classList.add("hidden");
  loadAdminTests();
}

function loadAdminTests(){
  const select = $("adminTestSelect");
  select.innerHTML = '<option value="">Select Test</option>';

  const filtered = allTests.filter(t => {
    const topicId = String(t.topicId || "").toLowerCase();
    const title = String(t.title || "").toLowerCase();
    const sub = String(t.subtitle || "").toLowerCase();
    const isMonthly = topicId.includes("monthly") || title.includes("monthly") || sub.includes("monthly");
    return adminTab === 'monthly' ? isMonthly : !isMonthly;
  });

  filtered.forEach(t => {
    const opt = document.createElement("option");
    opt.value = t.id;
    opt.textContent = t.title || t.id;
    if(t.id === selectedAdminTestId) opt.selected = true;
    select.appendChild(opt);
  });

  if(selectedAdminTestId){
    loadAdminQuestionsForTest(selectedAdminTestId);
  }
}

$("adminTestSelect").addEventListener("change", (e)=>{
  selectedAdminTestId = e.target.value;
  $("adminTestFormContainer").classList.add("hidden");
  $("adminQuestionFormContainer").classList.add("hidden");
  if(selectedAdminTestId){
    loadAdminQuestionsForTest(selectedAdminTestId);
    $("adminQuestionsSection").classList.remove("hidden");
  } else {
    $("adminQuestionsSection").classList.add("hidden");
  }
});

$("adminNewTestBtn").addEventListener("click", ()=>{
  selectedAdminTestId = '';
  $("adminTestSelect").value = '';
  $("adminTestFormHeading").textContent = "Create New Test Set";
  $("adminEditOriginalTestId").value = "";
  $("adminTestTitleInput").value = "";
  $("adminTestSubtitleInput").value = "";
  $("adminTestTopicInput").value = adminTab;
  $("adminTestFormContainer").classList.remove("hidden");
  $("adminQuestionsSection").classList.add("hidden");
  $("adminQuestionFormContainer").classList.add("hidden");
  $("adminTestFormContainer").scrollIntoView({ behavior: 'smooth' });
});

$("adminCancelTestFormBtn").addEventListener("click", ()=>{
  $("adminTestFormContainer").classList.add("hidden");
  if(selectedAdminTestId) $("adminQuestionsSection").classList.remove("hidden");
});

$("adminTestSetForm").addEventListener("submit", async (e)=>{
  e.preventDefault();
  const originalId = $("adminEditOriginalTestId").value;
  const title = $("adminTestTitleInput").value.trim();
  const subtitle = $("adminTestSubtitleInput").value.trim();
  const topicId = $("adminTestTopicInput").value;
  const newId = title.toLowerCase().replace(/[^a-z0-9]+/g, '_');

  try {
    const res = await fetch("/quiz/api/admin/save_test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ originalId, newId, title, subtitle, topicId })
    });
    const data = await res.json();
    if(res.ok && data.success){
      alert("Test set saved successfully!");
      $("adminTestFormContainer").classList.add("hidden");
      allTests = await apiGet("/quiz/api/tests");
      selectedAdminTestId = data.testId;
      loadAdminTests();
    } else {
      alert("Error: " + (data.error || "Failed to save test"));
    }
  } catch(err){
    alert("Network error: " + err.message);
  }
});

$("adminEditTestBtn").addEventListener("click", ()=>{
  if(!selectedAdminTestId) return;
  const test = allTests.find(t => t.id === selectedAdminTestId);
  if(!test) return;

  $("adminTestFormHeading").textContent = "Edit Test Set";
  $("adminEditOriginalTestId").value = test.id;
  $("adminTestTitleInput").value = test.title || "";
  $("adminTestSubtitleInput").value = test.subtitle || "";
  $("adminTestTopicInput").value = test.topicId || adminTab;
  $("adminTestFormContainer").classList.remove("hidden");
  $("adminTestFormContainer").scrollIntoView({ behavior: 'smooth' });
});

$("adminDeleteTestBtn").addEventListener("click", async ()=>{
  if(!selectedAdminTestId) return;
  if(!confirm("Are you sure you want to delete this test and all its questions?")) return;

  try {
    const res = await fetch("/quiz/api/admin/delete_test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ testId: selectedAdminTestId })
    });
    const data = await res.json();
    if(res.ok && data.success){
      alert("Test deleted successfully.");
      selectedAdminTestId = '';
      $("adminQuestionsSection").classList.add("hidden");
      allTests = await apiGet("/quiz/api/tests");
      loadAdminTests();
    } else {
      alert("Error: " + (data.error || "Failed to delete test"));
    }
  } catch(err){
    alert("Network error: " + err.message);
  }
});

async function loadAdminQuestionsForTest(testId){
  const container = $("adminQuestionsList");
  container.innerHTML = '<div class="loading">Loading questions...</div>';
  try {
    const questions = await apiGet("/quiz/api/questions/" + encodeURIComponent(testId));
    container.innerHTML = "";
    if(!questions.length){
      container.innerHTML = '<div class="empty">No questions found in this test.</div>';
      return;
    }

    questions.forEach((q, idx)=>{
      const card = document.createElement("div");
      card.className = "card";
      card.style.padding = "14px";
      card.style.marginBottom = "8px";
      card.innerHTML = `
        <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:10px;">
          <div>
            <b>${idx + 1}. ${esc(q.questionText)}</b>
            <div style="font-size:12px; color:var(--muted); margin-top:4px;">Ans: ${esc([q.option0,q.option1,q.option2,q.option3][q.correctOptionIndex]||"")}</div>
          </div>
          <div style="display:flex; gap:6px; flex:0 0 auto;">
            <button class="navBtn editQBtn" data-id="${esc(q.id)}" style="padding:6px 10px; font-size:12px;">✏️</button>
            <button class="navBtn deleteQBtn" data-id="${esc(q.id)}" style="padding:6px 10px; font-size:12px; background:#fff0f2; color:#d84f62;">🗑️</button>
          </div>
        </div>
      `;

      card.querySelector(".editQBtn").addEventListener("click", ()=>openEditQuestion(q));
      card.querySelector(".deleteQBtn").addEventListener("click", ()=>deleteQuestion(q.id));
      container.appendChild(card);
    });
  } catch(e){
    container.innerHTML = '<div class="empty">Failed to load questions.</div>';
  }
}

$("adminAddQuestionBtn").addEventListener("click", ()=>{
  if(!selectedAdminTestId){
    alert("Please select a test set first.");
    return;
  }
  $("adminQuestionFormTitle").textContent = "Add Question";
  $("adminEditQuestionId").value = "";
  $("adminQText").value = "";
  $("adminQOpt0").value = "";
  $("adminQOpt1").value = "";
  $("adminQOpt2").value = "";
  $("adminQOpt3").value = "";
  $("adminQCorrectIndex").value = "0";
  $("adminQExplanation").value = "";
  $("adminQuestionFormContainer").classList.remove("hidden");
  $("adminQuestionFormContainer").scrollIntoView({ behavior: 'smooth' });
});

$("adminCancelQBtn").addEventListener("click", ()=>{
  $("adminQuestionFormContainer").classList.add("hidden");
});

function openEditQuestion(q){
  $("adminQuestionFormTitle").textContent = "Edit Question";
  $("adminEditQuestionId").value = q.id;
  $("adminQText").value = q.questionText || "";
  $("adminQOpt0").value = q.option0 || "";
  $("adminQOpt1").value = q.option1 || "";
  $("adminQOpt2").value = q.option2 || "";
  $("adminQOpt3").value = q.option3 || "";
  $("adminQCorrectIndex").value = String(q.correctOptionIndex || 0);
  $("adminQExplanation").value = q.explanation || "";
  $("adminQuestionFormContainer").classList.remove("hidden");
  $("adminQuestionFormContainer").scrollIntoView({ behavior: 'smooth' });
}

$("adminQuestionForm").addEventListener("submit", async (e)=>{
  e.preventDefault();
  if(!selectedAdminTestId) return;

  const payload = {
    questionId: $("adminEditQuestionId").value,
    testId: selectedAdminTestId,
    questionText: $("adminQText").value.trim(),
    option0: $("adminQOpt0").value.trim(),
    option1: $("adminQOpt1").value.trim(),
    option2: $("adminQOpt2").value.trim(),
    option3: $("adminQOpt3").value.trim(),
    correctOptionIndex: parseInt($("adminQCorrectIndex").value, 10),
    explanation: $("adminQExplanation").value.trim()
  };

  try {
    const res = await fetch("/quiz/api/admin/save_question", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if(res.ok && data.success){
      alert("Question saved successfully!");
      $("adminQuestionFormContainer").classList.add("hidden");
      loadAdminQuestionsForTest(selectedAdminTestId);
      allTests = await apiGet("/quiz/api/tests");
    } else {
      alert("Error: " + (data.error || "Failed to save question"));
    }
  } catch(err){
    alert("Network error: " + err.message);
  }
});

async function deleteQuestion(questionId){
  if(!confirm("Delete this question?")) return;
  try {
    const res = await fetch("/quiz/api/admin/delete_question", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ questionId })
    });
    const data = await res.json();
    if(res.ok && data.success){
      loadAdminQuestionsForTest(selectedAdminTestId);
      allTests = await apiGet("/quiz/api/tests");
    } else {
      alert("Error: " + (data.error || "Failed to delete question"));
    }
  } catch(err){
    alert("Network error: " + err.message);
  }
}

// ============================================================
// ADMIN NOTES LOGIC
// ============================================================

async function loadAdminNotes(){
  const container = $("adminNotesList");
  container.innerHTML = '<div class="loading">Loading notes...</div>';
  try {
    const notes = await apiGet("/quiz/api/admin/notes");
    container.innerHTML = "";
    if(!notes.length){
      container.innerHTML = '<div class="empty">No daily notes found.</div>';
      return;
    }

    notes.forEach((note)=>{
      const card = document.createElement("div");
      card.className = "card";
      card.style.padding = "14px";
      card.style.marginBottom = "8px";
      card.innerHTML = `
        <div style="display:flex; justify-content:space-between; align-items:flex-start; gap:10px;">
          <div>
            <b>[${esc(note.dateString)}] ${esc(note.title)}</b>
            <div style="font-size:12px; color:var(--muted); margin-top:4px;">${esc(note.content.substring(0, 80))}...</div>
          </div>
          <div style="display:flex; gap:6px; flex:0 0 auto;">
            <button class="navBtn editNoteBtn" data-id="${esc(note.id)}" style="padding:6px 10px; font-size:12px;">✏️</button>
            <button class="navBtn deleteNoteBtn" data-id="${esc(note.id)}" style="padding:6px 10px; font-size:12px; background:#fff0f2; color:#d84f62;">🗑️</button>
          </div>
        </div>
      `;

      card.querySelector(".editNoteBtn").addEventListener("click", ()=>openEditNote(note));
      card.querySelector(".deleteNoteBtn").addEventListener("click", ()=>deleteNote(note.id));
      container.appendChild(card);
    });
  } catch(e){
    container.innerHTML = '<div class="empty">Failed to load notes.</div>';
  }
}

$("adminNewNoteBtn").addEventListener("click", ()=>{
  $("adminNoteFormHeading").textContent = "Create New Note";
  $("adminNoteId").value = "";
  $("adminNoteDateString").value = new Date().toISOString().slice(0, 10);
  $("adminNoteTitle").value = "";
  $("adminNoteContent").value = "";
  $("adminNoteCategory").value = "General";
  $("adminNoteFormContainer").classList.remove("hidden");
  $("adminNoteFormContainer").scrollIntoView({ behavior: 'smooth' });
});

$("adminCancelNoteBtn").addEventListener("click", ()=>{
  $("adminNoteFormContainer").classList.add("hidden");
});

function openEditNote(note){
  $("adminNoteFormHeading").textContent = "Edit Note";
  $("adminNoteId").value = note.id || "";
  $("adminNoteDateString").value = note.dateString || "";
  $("adminNoteTitle").value = note.title || "";
  $("adminNoteContent").value = note.content || "";
  $("adminNoteCategory").value = note.category || "General";
  $("adminNoteFormContainer").classList.remove("hidden");
  $("adminNoteFormContainer").scrollIntoView({ behavior: 'smooth' });
}

$("adminNoteForm").addEventListener("submit", async (e)=>{
  e.preventDefault();
  const payload = {
    id: $("adminNoteId").value.trim(),
    dateString: $("adminNoteDateString").value.trim(),
    title: $("adminNoteTitle").value.trim(),
    content: $("adminNoteContent").value.trim(),
    category: $("adminNoteCategory").value.trim() || "General",
    author: "Admin"
  };

  try {
    const res = await fetch("/quiz/api/admin/save_note", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    const data = await res.json();
    if(res.ok && data.success){
      alert("Note saved successfully to both collections!");
      $("adminNoteFormContainer").classList.add("hidden");
      loadAdminNotes();
    } else {
      alert("Error: " + (data.error || "Failed to save note"));
    }
  } catch(err){
    alert("Network error: " + err.message);
  }
});

async function deleteNote(noteId){
  if(!confirm("Delete this note from both collections?")) return;
  try {
    const res = await fetch("/quiz/api/admin/delete_note", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ noteId })
    });
    const data = await res.json();
    if(res.ok && data.success){
      loadAdminNotes();
    } else {
      alert("Error: " + (data.error || "Failed to delete note"));
    }
  } catch(err){
    alert("Network error: " + err.message);
  }
}

// Global modal and nav bindings
$("infoModalBtn").addEventListener("click",()=>{
  $("instructionsModal").classList.remove("hidden");
});
$("modalCloseBtn").addEventListener("click",()=>{
  $("instructionsModal").classList.add("hidden");
});
$("instructionsModal").addEventListener("click",(e)=>{
  if(e.target === $("instructionsModal")){
    $("instructionsModal").classList.add("hidden");
  }
});

$("googleButton").addEventListener("click",googleLogin);

$("homeNav").addEventListener("click",showHome);
$("topProfileChip").addEventListener("click",showProfile);
$("quizBack").addEventListener("click",()=>{
  if(confirm("Exit this quiz? Your progress will be lost.")){
    showHome();
  }
});
$("resultHome").addEventListener("click",showHome);
$("nextButton").addEventListener("click",nextQuestion);

$("profileThemeToggle").addEventListener("click",()=>{
  document.body.classList.toggle("dark");
  const dark=document.body.classList.contains("dark");
  localStorage.setItem("ca_theme",dark?"dark":"light");
  $("profileThemeToggle").textContent = dark ? "☀ Toggle" : "☽ Toggle";
});

$("profileLogoutBtn").addEventListener("click",async()=>{
  if(firebaseReady)await firebase.auth().signOut();
});

if(localStorage.getItem("ca_theme")==="dark"){
  document.body.classList.add("dark");
  $("profileThemeToggle").textContent = "☀ Toggle";
}else{
  $("profileThemeToggle").textContent = "☽ Toggle";
}
</script>
</body>
</html>
"""

    html = html.replace("__FIREBASE_CONFIG__", config_json)
    return html

# ============================================================
# DAILY VISITOR COUNTER
# ============================================================

@app.route("/quiz/api/visit", methods=["POST"])
def quiz_visit():
    try:
        db = get_firestore()

        today = datetime.now().strftime("%Y-%m-%d")
        doc_ref = db.collection("daily_visitors").document(today)
        transaction = db.transaction()

        @firestore.transactional
        def update_visitor_count(transaction, doc_ref):
            snapshot = doc_ref.get(transaction=transaction)
            if snapshot.exists:
                data = snapshot.to_dict() or {}
                count = int(data.get("count", 0) or 0) + 1
                transaction.update(doc_ref, {
                    "count": count,
                    "updatedAt": firestore.SERVER_TIMESTAMP
                })
            else:
                count = 1
                transaction.set(doc_ref, {
                    "date": today,
                    "count": count,
                    "createdAt": firestore.SERVER_TIMESTAMP,
                    "updatedAt": firestore.SERVER_TIMESTAMP
                })
            return count

        count = update_visitor_count(transaction, doc_ref)
        return jsonify({"success": True, "count": count})

    except Exception as e:
        print("[Visitor Counter Error]", e)
        return jsonify({"error": str(e)}), 500


@app.route("/quiz/api/visitors")
def quiz_visitors():
    try:
        db = get_firestore()
        today = datetime.now().strftime("%Y-%m-%d")
        doc = db.collection("daily_visitors").document(today).get()

        count = 0
        if doc.exists:
            data = doc.to_dict() or {}
            count = int(data.get("count", 0) or 0)

        return jsonify({"date": today, "count": count})

    except Exception as e:
        print("[Visitor Count Error]", e)
        return jsonify({"error": str(e)}), 500


# ============================================================
# ADMIN AUTH & API ENDPOINTS
# ============================================================

@app.route("/quiz/api/admin/login", methods=["POST"])
def admin_login():
    try:
        data = request.get_json() or {}
        password = data.get("password", "")
        remember = data.get("remember", False)

        ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "cab123")

        if password == ADMIN_PASSWORD:
            response = jsonify({"success": True})
            max_age = 30 * 24 * 60 * 60 if remember else None
            response.set_cookie("admin_auth", "true", max_age=max_age, httponly=True, samesite="Lax")
            return response
        else:
            return jsonify({"success": False, "error": "Incorrect admin password"}), 401
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/quiz/api/admin/check", methods=["GET"])
def admin_check():
    is_admin = request.cookies.get("admin_auth") == "true"
    return jsonify({"isAdmin": is_admin})

@app.route("/quiz/api/admin/notes", methods=["GET"])
def admin_get_notes():
    try:
        if request.cookies.get("admin_auth") != "true":
            return jsonify({"error": "Unauthorized"}), 401

        db = get_firestore()
        notes = []
        for doc in db.collection("daily_notes").stream():
            data = doc.to_dict()
            notes.append({
                "id": data.get("id") or doc.id,
                "dateString": data.get("dateString") or "",
                "title": data.get("title") or "",
                "content": data.get("content") or "",
                "category": data.get("category") or "General",
                "author": data.get("author") or "Admin"
            })
        notes.sort(key=lambda n: n.get("dateString", ""), reverse=True)
        return jsonify(notes)
    except Exception as e:
        print("[Admin Get Notes Error]", e)
        return jsonify({"error": str(e)}), 500

@app.route("/quiz/api/admin/save_note", methods=["POST"])
def admin_save_note():
    try:
        if request.cookies.get("admin_auth") != "true":
            return jsonify({"error": "Unauthorized"}), 401

        db = get_firestore()
        data = request.get_json() or {}
        note_id = data.get("id")
        date_string = data.get("dateString")
        title = data.get("title")
        content = data.get("content")

        if not date_string or not title or not content:
            return jsonify({"error": "Missing required fields"}), 400

        if not note_id:
            note_id = db.collection("daily_notes").document().id

        note_data = {
            "id": note_id,
            "dateString": date_string,
            "title": title,
            "content": content,
            "category": data.get("category", "General"),
            "author": data.get("author", "Admin"),
            "updatedAt": firestore.SERVER_TIMESTAMP
        }

        # Write to both collections (matching Android app requirements)
        db.collection("daily_notes").document(note_id).set(note_data, merge=True)
        db.collection("notes").document(note_id).set(note_data, merge=True)

        return jsonify({"success": True, "id": note_id})
    except Exception as e:
        print("[Admin Save Note Error]", e)
        return jsonify({"error": str(e)}), 500

@app.route("/quiz/api/admin/delete_note", methods=["POST"])
def admin_delete_note():
    try:
        if request.cookies.get("admin_auth") != "true":
            return jsonify({"error": "Unauthorized"}), 401

        db = get_firestore()
        data = request.get_json() or {}
        note_id = data.get("noteId")

        if not note_id:
            return jsonify({"error": "Missing noteId"}), 400

        db.collection("daily_notes").document(note_id).delete()
        db.collection("notes").document(note_id).delete()

        return jsonify({"success": True})
    except Exception as e:
        print("[Admin Delete Note Error]", e)
        return jsonify({"error": str(e)}), 500

@app.route("/quiz/api/admin/save_test", methods=["POST"])
def admin_save_test():
    try:
        if request.cookies.get("admin_auth") != "true":
            return jsonify({"error": "Unauthorized"}), 401

        db = get_firestore()
        data = request.get_json() or {}
        original_id = data.get("originalId", "")
        title = data.get("title", "")
        subtitle = data.get("subtitle", "")
        topic_id = data.get("topicId", "daily")

        if not title:
            return jsonify({"error": "Title is required"}), 400

        new_id = title.lower().replace("/", "-").strip()
        new_id = re.sub(r'[^a-z0-9-_]+', '_', new_id)

        test_ref = db.collection("custom_tests").document(new_id)

        if original_id and original_id != new_id:
            old_ref = db.collection("custom_tests").document(original_id)
            if old_ref.get().exists:
                old_ref.delete()
                q_docs = db.collection("custom_questions").where("testId", "==", original_id).stream()
                for q_doc in q_docs:
                    q_data = q_doc.to_dict()
                    q_data["testId"] = new_id
                    db.collection("custom_questions").document(q_doc.id).set(q_data)

        test_ref.set({
            "id": new_id,
            "title": title,
            "subtitle": subtitle,
            "topicId": topic_id,
            "difficulty": "Practice",
            "updatedAt": firestore.SERVER_TIMESTAMP
        }, merge=True)

        return jsonify({"success": True, "testId": new_id})
    except Exception as e:
        print("[Admin Save Test Error]", e)
        return jsonify({"error": str(e)}), 500

@app.route("/quiz/api/admin/delete_test", methods=["POST"])
def admin_delete_test():
    try:
        if request.cookies.get("admin_auth") != "true":
            return jsonify({"error": "Unauthorized"}), 401

        db = get_firestore()
        data = request.get_json() or {}
        test_id = data.get("testId")

        if not test_id:
            return jsonify({"error": "Missing testId"}), 400

        db.collection("custom_tests").document(test_id).delete()

        q_docs = db.collection("custom_questions").where("testId", "==", test_id).stream()
        for q_doc in q_docs:
            q_doc.reference.delete()

        return jsonify({"success": True})
    except Exception as e:
        print("[Admin Delete Test Error]", e)
        return jsonify({"error": str(e)}), 500

@app.route("/quiz/api/admin/save_question", methods=["POST"])
def admin_save_question():
    try:
        if request.cookies.get("admin_auth") != "true":
            return jsonify({"error": "Unauthorized"}), 401

        db = get_firestore()
        data = request.get_json() or {}
        question_id = data.get("questionId")
        test_id = data.get("testId")
        question_text = data.get("questionText")

        if not test_id or not question_text:
            return jsonify({"error": "Missing testId or questionText"}), 400

        if question_id:
            q_ref = db.collection("custom_questions").document(question_id)
        else:
            q_ref = db.collection("custom_questions").document()

        q_ref.set({
            "id": q_ref.id,
            "testId": test_id,
            "questionText": question_text,
            "option0": data.get("option0", ""),
            "option1": data.get("option1", ""),
            "option2": data.get("option2", ""),
            "option3": data.get("option3", ""),
            "correctOptionIndex": int(data.get("correctOptionIndex", 0)),
            "explanation": data.get("explanation", ""),
            "updatedAt": firestore.SERVER_TIMESTAMP
        }, merge=True)

        return jsonify({"success": True, "questionId": q_ref.id})
    except Exception as e:
        print("[Admin Save Question Error]", e)
        return jsonify({"error": str(e)}), 500

@app.route("/quiz/api/admin/delete_question", methods=["POST"])
def admin_delete_question():
    try:
        if request.cookies.get("admin_auth") != "true":
            return jsonify({"error": "Unauthorized"}), 401

        db = get_firestore()
        data = request.get_json() or {}
        question_id = data.get("questionId")

        if not question_id:
            return jsonify({"error": "Missing questionId"}), 400

        db.collection("custom_questions").document(question_id).delete()
        return jsonify({"success": True})
    except Exception as e:
        print("[Admin Delete Question Error]", e)
        return jsonify({"error": str(e)}), 500

# ============================================================
# QUIZ FIRESTORE API
# ============================================================

@app.route("/quiz/api/attempt", methods=["POST"])
def record_attempt():
    try:
        db = get_firestore()
        body = request.get_json() or {}
        test_id = body.get("testId")
        if not test_id:
            return jsonify({"error": "Missing testId"}), 400

        doc_ref = db.collection("test_attempts").document(test_id)
        doc = doc_ref.get()
        if doc.exists:
            current_count = int(doc.to_dict().get("count", 0))
            doc_ref.update({"count": current_count + 1})
        else:
            doc_ref.set({"testId": test_id, "count": 1})

        return jsonify({"success": True})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/quiz/api/tests")
def quiz_tests():
    try:
        db = get_firestore()
        tests = []
        for doc in db.collection("custom_tests").stream():
            data = doc.to_dict()
            doc_id = doc.id
            title = data.get("title") or ""
            
            parsed_millis = 0
            combined_str = f"{doc_id} {title}"
            match = re.search(r'(?:20\d{2})?[^\w]?([a-zA-Z]{3,9})\s+(\d{1,2})', combined_str)
            if match:
                try:
                    month_str, day_str = match.groups()
                    date_obj = datetime.strptime(f"2026 {month_str} {day_str}", "%Y %b %d")
                    parsed_millis = int(date_obj.timestamp() * 1000)
                except:
                    pass

            tests.append({
                "id": data.get("id") or doc_id,
                "topicId": data.get("topicId") or "",
                "title": title,
                "subtitle": data.get("subtitle") or "",
                "durationMinutes": data.get("durationMinutes") or 0,
                "difficulty": data.get("difficulty") or "",
                "dateMillis": parsed_millis,
                "questionCount": 0,
                "globalAttempts": 0,
            })
            
        question_counts = {}
        for doc in db.collection("custom_questions").stream():
            data = doc.to_dict()
            test_id = data.get("testId")
            if test_id:
                question_counts[test_id] = question_counts.get(test_id, 0) + 1

        attempt_counts = {}
        try:
            for doc in db.collection("test_attempts").stream():
                data = doc.to_dict()
                t_id = data.get("testId")
                if t_id:
                    attempt_counts[t_id] = attempt_counts.get(t_id, 0) + int(data.get("count", 1))
        except Exception:
            pass

        for test in tests:
            test["questionCount"] = question_counts.get(test["id"], 0)
            test["globalAttempts"] = attempt_counts.get(test["id"], 0)

        tests.sort(key=lambda t: t.get("dateMillis", 0), reverse=True)

        return jsonify(tests)
    except Exception as e:
        print("[Quiz Firestore tests error]", e)
        return jsonify({"error": str(e)}), 500

@app.route("/quiz/api/questions/<path:test_id>")
def quiz_questions(test_id):
    try:
        db = get_firestore()
        questions = []
        docs = db.collection("custom_questions").where("testId", "==", test_id).stream()
        for doc in docs:
            data = doc.to_dict()
            questions.append({
                "id": data.get("id") or doc.id,
                "testId": data.get("testId") or "",
                "topicId": data.get("topicId") or "",
                "questionText": data.get("questionText") or "",
                "option0": data.get("option0") or "",
                "option1": data.get("option1") or "",
                "option2": data.get("option2") or "",
                "option3": data.get("option3") or "",
                "correctOptionIndex": data.get("correctOptionIndex", 0),
                "explanation": data.get("explanation") or "",
                "hint": data.get("hint") or "",
            })
        return jsonify(questions)
    except Exception as e:
        print("[Quiz Firestore questions error]", e)
        return jsonify({"error": str(e)}), 500

# ============================================================
# RUN (Koyeb Port Configured)
# ============================================================

if __name__ == "__main__":
    print("[Startup] CA Blockbuster server starting...")
    print("[Startup] Firestore configured:", bool(os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON")))
    threading.Thread(target=telegram_updater, daemon=True).start()
    threading.Thread(target=audio_updater, daemon=True).start()
    
    port = int(os.environ.get("PORT", 8000))
    app.run(host="0.0.0.0", port=port)
