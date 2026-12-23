import html
import json
import os
import threading
import xml.etree.ElementTree as ET
from pathlib import Path

import feedparser
import firebase_admin
import requests
from bs4 import BeautifulSoup
from firebase_admin import credentials, firestore
from flask import Flask, Response, jsonify, request

app = Flask(__name__)

# ============================================================
# CONFIG
# ============================================================

XML_FOLDER = Path(os.environ.get("XML_FOLDER", "telegram_xml"))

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

QUIZ_COLLECTION_CANDIDATES = (
    "quiz_tests",
    "tests",
    "quizzes",
    "ca_tests",
    "mock_tests",
    "psc_tests",
)

XML_FOLDER.mkdir(parents=True, exist_ok=True)
_feed_lock = threading.Lock()

# ============================================================
# FIRESTORE
# ============================================================

_firestore_db = None
_resolved_quiz_collection = None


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


def _is_monthly_doc(data: dict) -> bool:
    for key in ("section", "category", "type", "group", "tab", "mode"):
        val = str(data.get(key) or "").strip().lower()
        if "monthly" in val:
            return True
    return False


def _normalize_question_obj(q: dict):
    if not isinstance(q, dict):
        return None
    options = q.get("options") or q.get("choices") or []
    if not isinstance(options, list) or not options:
        # Support A/B/C/D maps if present
        mapped = [q[k] for k in ("A", "B", "C", "D") if k in q]
        options = mapped
    if not options:
        return None

    answer_idx = q.get(
        "answer_index",
        q.get("correctIndex", q.get("correct_index", q.get("answer", 0))),
    )
    if isinstance(answer_idx, str):
        stripped = answer_idx.strip().upper()
        letter_map = {"A": 0, "B": 1, "C": 2, "D": 3}
        if stripped in letter_map:
            answer_idx = letter_map[stripped]
        elif stripped.isdigit():
            answer_idx = int(stripped)
    if not isinstance(answer_idx, int) or answer_idx < 0 or answer_idx >= len(options):
        answer_idx = 0

    return {
        "question": str(q.get("question") or q.get("text") or q.get("title") or ""),
        "options": [str(o) for o in options],
        "answer_index": answer_idx,
        "explanation": str(q.get("explanation") or q.get("note") or q.get("reason") or ""),
    }


def _normalize_questions(doc_ref, raw_questions):
    normalized = []
    for q in raw_questions or []:
        item = _normalize_question_obj(q)
        if item:
            normalized.append(item)

    if normalized:
        return normalized

    # Fallback: check `questions` subcollection if questions aren't inline
    try:
        sub_docs = list(doc_ref.collection("questions").limit(200).stream())
        for sd in sub_docs:
            item = _normalize_question_obj(sd.to_dict() or {})
            if item:
                normalized.append(item)
    except Exception:
        pass
    return normalized


def _resolve_quiz_collection(db):
    global _resolved_quiz_collection
    if _resolved_quiz_collection:
        return _resolved_quiz_collection

    for name in QUIZ_COLLECTION_CANDIDATES:
        docs = list(db.collection(name).limit(1).stream())
        if docs:
            _resolved_quiz_collection = name
            return name

    for col in db.collections():
        if col.id.startswith("quiz") or "test" in col.id:
            docs = list(col.limit(1).stream())
            if docs:
                _resolved_quiz_collection = col.id
                return col.id

    return "quiz_tests"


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
.wrap{max-width:1100px;margin:0 auto}
h1{margin:4px 0 18px;text-align:center;font-size:26px;color:#1f2937}
.grid{display:grid;gap:16px;grid-template-columns:repeat(2,minmax(0,1fr))}
.tile{display:flex;flex-direction:column;align-items:center;justify-content:center;min-height:150px;padding:20px 14px;border-radius:20px;text-decoration:none;color:#fff;font-weight:800;text-align:center;box-shadow:0 8px 20px rgba(0,0,0,.12);border:3px solid transparent;outline:none}
.tile:focus,.tile:hover{border-color:#111827}
.key-badge{display:inline-block;font-size:12px;font-weight:800;background:rgba(255,255,255,.25);padding:2px 8px;border-radius:999px;margin-bottom:8px}
.icon{font-size:38px;line-height:1;margin-bottom:10px}
.label{font-size:18px;line-height:1.25}
.t1{background:#2563eb}.t2{background:#059669}.t3{background:#ea580c}
@media (max-width:360px){
  body{padding:8px}
  .grid{grid-template-columns:1fr;gap:8px}
  .tile{min-height:72px;padding:12px 10px;border-radius:12px;flex-direction:row;justify-content:flex-start;gap:10px;text-align:left}
  .key-badge,.icon{margin:0}.icon{font-size:24px}.label{font-size:15px}
}
@media (min-width:900px){
  body{padding:36px 24px}
  .grid{grid-template-columns:repeat(3,minmax(0,1fr));gap:22px}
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
    <a class="tile t3" href="/quiz" accesskey="3" data-key="3"><span class="key-badge">3</span><span class="icon">🎓</span><span class="label">Open Quiz</span></a>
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
# QUIZ API (NO GOOGLE AUTH, NO MONTHLY SECTION)
# ============================================================

@app.route("/api/quiz/tests")
def api_quiz_tests():
    try:
        db = get_firestore()
        col_name = _resolve_quiz_collection(db)
        docs = list(db.collection(col_name).limit(100).stream())
        tests = []
        for doc in docs:
            data = doc.to_dict() or {}
            if _is_monthly_doc(data):
                continue
            questions = _normalize_questions(doc.reference, data.get("questions") or data.get("items"))
            q_count = len(questions) or int(data.get("question_count") or data.get("totalQuestions") or 0)
            tests.append({
                "id": doc.id,
                "title": str(data.get("title") or data.get("name") or doc.id),
                "question_count": q_count,
                "duration_sec": int(data.get("duration_sec") or max(60, q_count * 45)),
            })
        return jsonify({"tests": tests, "collection": col_name})
    except Exception as exc:
        print("[Quiz Tests Error]", exc)
        return jsonify({"tests": [], "error": str(exc)}), 500


@app.route("/api/quiz/test/<path:test_id>")
def api_quiz_test(test_id: str):
    try:
        db = get_firestore()
        col_name = _resolve_quiz_collection(db)
        doc = db.collection(col_name).document(test_id).get()
        if not doc.exists:
            return jsonify({"error": "Test not found"}), 404
        data = doc.to_dict() or {}
        questions = _normalize_questions(doc.reference, data.get("questions") or data.get("items"))
        return jsonify({
            "id": doc.id,
            "title": str(data.get("title") or data.get("name") or doc.id),
            "duration_sec": int(data.get("duration_sec") or max(60, len(questions) * 45)),
            "questions": questions,
        })
    except Exception as exc:
        print("[Quiz Test Error]", exc)
        return jsonify({"error": str(exc)}), 500


# ============================================================
# QUIZ WEB APP (NO GOOGLE LOGIN, NO MONTHLY SECTION)
# ============================================================

@app.route("/quiz")
@app.route("/quiz/test/<path:test_id>")
def quiz_app(test_id=None):
    initial_test_id = json.dumps(test_id or "")
    return f"""<!DOCTYPE html>
<html lang="ml">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>CA Blockbuster Quiz</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
*{{box-sizing:border-box}}
body{{margin:0;font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:#f4f6fb;color:#111827;padding:14px}}
.wrap{{max-width:780px;margin:0 auto}}
.top{{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:14px}}
.btn{{border:0;border-radius:10px;padding:10px 14px;font-weight:700;cursor:pointer;text-decoration:none;display:inline-block;font-size:14px}}
.btn-home{{background:#e5e7eb;color:#111827}}
.btn-primary{{background:#2563eb;color:#fff}}
.btn-success{{background:#059669;color:#fff}}
.card{{background:#fff;border-radius:16px;padding:16px;box-shadow:0 4px 14px rgba(0,0,0,.06);margin-bottom:12px}}
.test-item{{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:12px 14px;border:1px solid #e5e7eb;border-radius:12px;margin-bottom:10px;background:#fafbff}}
.meta{{color:#6b7280;font-size:13px}}
.q-head{{display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;font-weight:700;color:#374151}}
.q-text{{font-size:18px;font-weight:700;line-height:1.55;margin-bottom:14px}}
.opt{{display:block;width:100%;text-align:left;padding:12px 14px;margin-bottom:8px;border:2px solid #d1d5db;border-radius:12px;background:#fff;font-size:15px;cursor:pointer}}
.opt.selected{{border-color:#2563eb;background:#eff6ff}}
.opt.correct{{border-color:#059669;background:#ecfdf5}}
.opt.wrong{{border-color:#dc2626;background:#fef2f2}}
.exp{{margin-top:10px;padding:10px 12px;border-radius:10px;background:#f3f4f6;font-size:14px;line-height:1.5}}
.nav-row{{display:flex;gap:10px;margin-top:12px}}
.nav-row .btn{{flex:1}}
.score-box{{text-align:center;padding:18px}}
.score-num{{font-size:36px;font-weight:800;color:#2563eb}}
</style>
</head>
<body>
<div class="wrap">
  <div class="top">
    <a class="btn btn-home" href="/">Home</a>
    <h2 style="margin:0;font-size:20px">CA Blockbuster Quiz</h2>
    <span id="timer" class="meta" style="font-weight:700"></span>
  </div>
  <div id="app" class="card">Loading quizzes...</div>
</div>
<script>
const INITIAL_TEST_ID = {initial_test_id};
const tg = window.Telegram && window.Telegram.WebApp;
if (tg) {{ tg.ready(); tg.expand(); }}

let currentTest = null;
let answers = {{}};
let qIndex = 0;
let timerId = null;
let remainingSec = 0;

function stopTimer() {{
  if (timerId) {{ clearInterval(timerId); timerId = null; }}
}}

function startTimer(sec) {{
  stopTimer();
  remainingSec = sec || 0;
  const el = document.getElementById("timer");
  function tick() {{
    const m = Math.floor(remainingSec / 60);
    const s = remainingSec % 60;
    el.textContent = remainingSec > 0 ? `${{m}}:${{String(s).padStart(2, "0")}}` : "";
    if (remainingSec <= 0) {{ stopTimer(); if (currentTest) submitQuiz(); return; }}
    remainingSec -= 1;
  }}
  tick();
  timerId = setInterval(tick, 1000);
}}

async function loadTestList() {{
  stopTimer();
  document.getElementById("timer").textContent = "";
  const appEl = document.getElementById("app");
  appEl.innerHTML = "Loading quizzes...";
  try {{
    const res = await fetch("/api/quiz/tests");
    const data = await res.json();
    const tests = data.tests || [];
    if (!tests.length) {{
      appEl.innerHTML = `<p class='meta'>No quizzes available right now.${{data.error ? " (" + escapeHtml(data.error) + ")" : ""}}</p>`;
      return;
    }}
    appEl.innerHTML = tests.map(t => `
      <div class="test-item">
        <div>
          <div style="font-weight:700">${{escapeHtml(t.title)}}</div>
          <div class="meta">${{t.question_count}} questions</div>
        </div>
        <button class="btn btn-primary" onclick="openTest('${{encodeURIComponent(t.id)}}')">Start</button>
      </div>
    `).join("");
  }} catch (e) {{
    appEl.innerHTML = "<p class='meta'>Failed to load quizzes.</p>";
  }}
}}

async function openTest(encodedId) {{
  const testId = decodeURIComponent(encodedId);
  const appEl = document.getElementById("app");
  appEl.innerHTML = "Loading test...";
  try {{
    const res = await fetch(`/api/quiz/test/${{encodeURIComponent(testId)}}`);
    if (!res.ok) {{ appEl.innerHTML = "<p class='meta'>Test not found.</p>"; return; }}
    currentTest = await res.json();
    answers = {{}};
    qIndex = 0;
    startTimer(currentTest.duration_sec || 300);
    renderQuestion();
  }} catch (e) {{
    appEl.innerHTML = "<p class='meta'>Failed to load test.</p>";
  }}
}}

function renderQuestion() {{
  const qs = currentTest.questions || [];
  const appEl = document.getElementById("app");
  if (!qs.length) {{
    appEl.innerHTML = "<p class='meta'>This test has no questions.</p><button class='btn btn-home' onclick='loadTestList()'>Back</button>";
    return;
  }}
  const q = qs[qIndex];
  const picked = answers[qIndex];
  const optsHtml = q.options.map((opt, idx) => {{
    let cls = "opt";
    if (picked === idx) cls += " selected";
    return `<button class="${{cls}}" onclick="pickOption(${{idx}})">${{escapeHtml(opt)}}</button>`;
  }}).join("");

  appEl.innerHTML = `
    <div class="q-head">
      <span>${{escapeHtml(currentTest.title)}}</span>
      <span>${{qIndex + 1}} / ${{qs.length}}</span>
    </div>
    <div class="q-text">${{escapeHtml(q.question)}}</div>
    <div>${{optsHtml}}</div>
    <div class="nav-row">
      <button class="btn btn-home" onclick="prevQ()" ${{qIndex === 0 ? "disabled" : ""}}>Previous</button>
      ${{qIndex < qs.length - 1
        ? `<button class="btn btn-primary" onclick="nextQ()">Next</button>`
        : `<button class="btn btn-success" onclick="submitQuiz()">Submit</button>`}}
    </div>
  `;
}}

function pickOption(idx) {{
  answers[qIndex] = idx;
  renderQuestion();
}}

function prevQ() {{ if (qIndex > 0) {{ qIndex -= 1; renderQuestion(); }} }}
function nextQ() {{ if (qIndex < currentTest.questions.length - 1) {{ qIndex += 1; renderQuestion(); }} }}

function submitQuiz() {{
  stopTimer();
  const qs = currentTest.questions || [];
  let correct = 0;
  const reviewHtml = qs.map((q, i) => {{
    const picked = answers[i];
    const isRight = picked === q.answer_index;
    if (isRight) correct += 1;
    const opts = q.options.map((opt, idx) => {{
      let cls = "opt";
      if (idx === q.answer_index) cls += " correct";
      else if (idx === picked) cls += " wrong";
      return `<div class="${{cls}}">${{escapeHtml(opt)}}</div>`;
    }}).join("");
    const exp = q.explanation ? `<div class="exp">${{escapeHtml(q.explanation)}}</div>` : "";
    return `<div class="card"><div class="q-text">${{i + 1}}. ${{escapeHtml(q.question)}}</div>${{opts}}${{exp}}</div>`;
  }}).join("");

  document.getElementById("app").innerHTML = `
    <div class="score-box">
      <div class="score-num">${{correct}} / ${{qs.length}}</div>
      <div class="meta" style="margin-top:6px">${{escapeHtml(currentTest.title)}}</div>
      <div style="margin-top:14px;display:flex;gap:10px;justify-content:center">
        <button class="btn btn-primary" onclick="openTest('${{encodeURIComponent(currentTest.id)}}')">Retry</button>
        <button class="btn btn-home" onclick="loadTestList()">All Quizzes</button>
      </div>
    </div>
    ${{reviewHtml}}
  `;
}}

function escapeHtml(str) {{
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}}

if (INITIAL_TEST_ID) {{
  openTest(encodeURIComponent(INITIAL_TEST_ID));
}} else {{
  loadTestList();
}}
</script>
</body>
</html>"""


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    app.run(host="0.0.0.0", port=port)
