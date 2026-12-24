from concurrent.futures import ThreadPoolExecutor
import html
import json
import os
import re
import threading
import time
import unicodedata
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
CACHE_TTL_SEC = int(os.environ.get("QUIZ_CACHE_TTL_SEC", "300"))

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
_cache_lock = threading.Lock()

# ============================================================
# FIRESTORE + IN-MEMORY CACHE
# ============================================================

_firestore_db = None
_resolved_quiz_collection = None
_tests_cache = {"expires": 0.0, "payload": None}
_test_detail_cache = {}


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


def _parse_sort_key(title: str) -> tuple:
    months = {
        "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
        "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6,
        "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "september": 9,
        "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
    }
    m_iso = re.search(r"\b(20\d{2})[-/](\d{1,2})[-/](\d{1,2})\b", title)
    if m_iso:
        return (int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
    m_txt = re.search(r"\b(20\d{2})\s+([A-Za-z]+)\s+(\d{1,2})\b", title)
    if m_txt:
        mo = months.get(m_txt.group(2).lower(), 0)
        return (int(m_txt.group(1)), mo, int(m_txt.group(3)))
    return (0, 0, 0)


def _norm_compare(s: str) -> str:
    s = unicodedata.normalize("NFC", str(s or ""))
    s = re.sub(r"[\u200b\u200c\u200d\ufeff\u00a0]", " ", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def _extract_question_text(q: dict) -> str:
    for k in (
        "question", "question_ml", "questionText", "question_text",
        "q", "prompt", "text", "title", "body", "statement",
    ):
        val = q.get(k)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _extract_options_and_flag_index(q: dict) -> tuple[list[str], int | None]:
    for k in ("options", "choices", "answers", "opts"):
        val = q.get(k)
        if isinstance(val, list) and val:
            opts = []
            flag_idx = None
            for i, item in enumerate(val):
                if isinstance(item, dict):
                    label = (
                        item.get("text")
                        or item.get("option")
                        or item.get("label")
                        or item.get("value")
                        or ""
                    )
                    opts.append(str(label))
                    if item.get("isCorrect") or item.get("is_correct") or item.get("correct"):
                        flag_idx = i
                else:
                    opts.append(str(item))
            return opts, flag_idx
        if isinstance(val, dict) and val:
            ordered = [
                val[key]
                for key in ("A", "B", "C", "D", "a", "b", "c", "d", "0", "1", "2", "3")
                if key in val
            ]
            if ordered:
                return [str(o) for o in ordered], None

    mapped = [
        q[k]
        for k in ("A", "B", "C", "D", "optionA", "optionB", "optionC", "optionD")
        if k in q
    ]
    return [str(o) for o in mapped], None


def _extract_answer_index(
    q: dict, options: list[str], flag_idx: int | None, external_answer=None
) -> int:
    opt_count = len(options)
    if opt_count == 0:
        return 0
    if flag_idx is not None and 0 <= flag_idx < opt_count:
        return flag_idx

    raw = external_answer
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        for k in (
            "correctAnswer", "correct_answer", "answerText", "answer_text",
            "answer_index", "answerIndex", "correctIndex", "correct_index",
            "correctOption", "correct_option", "correct", "answer", "ans", "key",
        ):
            if k in q and q[k] is not None and str(q[k]).strip() != "":
                raw = q[k]
                break

    if isinstance(raw, bool) or raw is None:
        return 0

    if isinstance(raw, str):
        s = raw.strip()
        norm_opts = [_norm_compare(o) for o in options]
        norm_s = _norm_compare(s)
        if norm_s in norm_opts:
            return norm_opts.index(norm_s)

        letter_map = {"A": 0, "B": 1, "C": 2, "D": 3, "E": 4}
        upper_s = s.upper()
        if upper_s in letter_map and letter_map[upper_s] < opt_count:
            return letter_map[upper_s]

        m_opt = re.match(r"^(?:OPTION\s*)?([A-E])[\).\:\-\s]*$", upper_s)
        if m_opt:
            idx = letter_map[m_opt.group(1)]
            if idx < opt_count:
                return idx

        if s.isdigit():
            idx = int(s)
            if 0 <= idx < opt_count:
                return idx
            if 1 <= idx <= opt_count:
                return idx - 1

        for i, no in enumerate(norm_opts):
            if no and len(norm_s) >= 4 and norm_s in no:
                return i
        return 0

    if isinstance(raw, (int, float)):
        idx = int(raw)
        if 0 <= idx < opt_count:
            return idx
        if 1 <= idx <= opt_count:
            return idx - 1
    return 0


def _lookup_external_answer(doc_data: dict, idx: int, doc_id: str):
    ans_map = (
        doc_data.get("answers")
        or doc_data.get("correct_answers")
        or doc_data.get("correctAnswers")
    )
    if isinstance(ans_map, list) and idx < len(ans_map):
        return ans_map[idx]
    if isinstance(ans_map, dict):
        for key in (doc_id, str(idx), f"q{idx}", f"q{idx + 1}"):
            if key in ans_map:
                return ans_map[key]
    return None


def _normalize_question_obj(q: dict, external_answer=None):
    if not isinstance(q, dict):
        return None
    options, flag_idx = _extract_options_and_flag_index(q)
    if not options:
        return None
    q_text = _extract_question_text(q)
    exp = ""
    for k in ("explanation", "note", "reason", "desc", "description", "solution"):
        val = q.get(k)
        if isinstance(val, str) and val.strip():
            exp = val.strip()
            break
    day_label = ""
    for k in ("day", "date", "source_date", "quiz_day", "label"):
        val = q.get(k)
        if isinstance(val, str) and val.strip():
            day_label = val.strip()
            break
    return {
        "question": q_text,
        "options": options,
        "answer_index": _extract_answer_index(q, options, flag_idx, external_answer),
        "explanation": exp,
        "day": day_label,
    }


def _normalize_questions(doc_ref, doc_data: dict, raw_questions, check_subcollection: bool = True):
    normalized = []
    for i, q in enumerate(raw_questions or []):
        q_id = str(q.get("id") or "") if isinstance(q, dict) else ""
        ext_ans = _lookup_external_answer(doc_data, i, q_id)
        item = _normalize_question_obj(q, ext_ans)
        if item:
            normalized.append(item)

    if normalized or not check_subcollection:
        return normalized

    try:
        sub_docs = list(doc_ref.collection("questions").limit(200).stream())
        for i, sd in enumerate(sub_docs):
            sd_data = sd.to_dict() or {}
            ext_ans = _lookup_external_answer(doc_data, i, sd.id)
            item = _normalize_question_obj(sd_data, ext_ans)
            if item:
                normalized.append(item)
    except Exception:
        pass
    return normalized


def _count_subcollection_questions(doc_ref) -> int:
    try:
        return sum(1 for _ in doc_ref.collection("questions").limit(200).stream())
    except Exception:
        return 0


def _resolve_quiz_collection(db):
    global _resolved_quiz_collection
    if _resolved_quiz_collection:
        return _resolved_quiz_collection

    env_col = os.environ.get("FIRESTORE_QUIZ_COLLECTION", "").strip()
    if env_col:
        _resolved_quiz_collection = env_col
        return env_col

    for name in QUIZ_COLLECTION_CANDIDATES:
        if list(db.collection(name).limit(1).stream()):
            _resolved_quiz_collection = name
            return name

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
# QUIZ API (CACHED + BOUNDED SUBCOLLECTION COUNT)
# ============================================================

@app.route("/api/quiz/tests")
def api_quiz_tests():
    force_refresh = request.args.get("refresh") == "1"
    now = time.monotonic()

    if not force_refresh:
        with _cache_lock:
            if _tests_cache["payload"] is not None and now < _tests_cache["expires"]:
                return jsonify(_tests_cache["payload"])

    try:
        db = get_firestore()
        col_name = _resolve_quiz_collection(db)
        docs = list(db.collection(col_name).limit(150).stream())

        entries = []
        need_sub_count = []
        for doc in docs:
            data = doc.to_dict() or {}
            if _is_monthly_doc(data):
                continue
            raw_q = data.get("questions") or data.get("items") or data.get("mcqs") or []
            explicit_count = (
                data.get("question_count")
                or data.get("questionCount")
                or data.get("totalQuestions")
                or data.get("total_questions")
                or data.get("questions_count")
                or data.get("count")
            )
            if isinstance(raw_q, list) and raw_q:
                q_count = len(raw_q)
            elif explicit_count is not None:
                q_count = int(explicit_count)
            else:
                q_count = 0
                need_sub_count.append(doc)

            title = str(data.get("title") or data.get("name") or doc.id)
            entries.append({
                "id": doc.id,
                "title": title,
                "question_count": q_count,
                "duration_sec": int(data.get("duration_sec") or max(60, q_count * 30)),
                "_sort": _parse_sort_key(title),
            })

        if need_sub_count:
            sub_map = {}
            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = {
                    pool.submit(_count_subcollection_questions, d.reference): d.id
                    for d in need_sub_count[:20]
                }
                for fut, doc_id in futures.items():
                    sub_map[doc_id] = fut.result()

            for item in entries:
                if item["question_count"] == 0 and item["id"] in sub_map:
                    cnt = sub_map[item["id"]]
                    item["question_count"] = cnt
                    item["duration_sec"] = max(60, cnt * 30)

        entries.sort(key=lambda t: t["_sort"], reverse=True)
        tests = [
            {
                "id": item["id"],
                "title": item["title"],
                "question_count": item["question_count"],
                "duration_sec": item["duration_sec"],
            }
            for item in entries
        ]

        payload = {"tests": tests, "collection": col_name}
        if tests:
            with _cache_lock:
                _tests_cache["payload"] = payload
                _tests_cache["expires"] = now + CACHE_TTL_SEC
        return jsonify(payload)
    except Exception as exc:
        print("[Quiz Tests Error]", exc)
        return jsonify({"tests": [], "error": str(exc)}), 500


@app.route("/api/quiz/test/<path:test_id>")
def api_quiz_test(test_id: str):
    force_refresh = request.args.get("refresh") == "1"
    now = time.monotonic()

    if not force_refresh:
        with _cache_lock:
            cached = _test_detail_cache.get(test_id)
            if cached and now < cached["expires"]:
                return jsonify(cached["payload"])

    try:
        db = get_firestore()
        col_name = _resolve_quiz_collection(db)
        doc = db.collection(col_name).document(test_id).get()
        if not doc.exists:
            return jsonify({"error": "Test not found"}), 404
        data = doc.to_dict() or {}
        raw_q = data.get("questions") or data.get("items") or data.get("mcqs") or []
        questions = _normalize_questions(doc.reference, data, raw_q, check_subcollection=True)
        payload = {
            "id": doc.id,
            "title": str(data.get("title") or data.get("name") or doc.id),
            "duration_sec": max(30, len(questions) * 30),
            "questions": questions,
        }
        if questions:
            with _cache_lock:
                _test_detail_cache[test_id] = {
                    "payload": payload,
                    "expires": now + CACHE_TTL_SEC,
                }
        return jsonify(payload)
    except Exception as exc:
        print("[Quiz Test Error]", exc)
        return jsonify({"error": str(exc)}), 500


# ============================================================
# QUIZ WEB APP (ANDROID PARITY, NO GOOGLE LOGIN, NO MONTHLY)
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
:root{{
  --bg:#f3f6fb; --surface:#ffffff; --ink:#0f172a; --muted:#64748b;
  --line:#e2e8f0; --brand:#1d4ed8; --brand-ink:#ffffff;
  --ok:#047857; --ok-bg:#ecfdf5; --bad:#b91c1c; --bad-bg:#fef2f2;
}}
*{{box-sizing:border-box}}
body{{
  margin:0; background:var(--bg); color:var(--ink);
  font-family:"Noto Sans Malayalam","Manjari",system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
  line-height:1.6; padding:96px 14px 48px;
}}
.wrap{{max-width:860px;margin:0 auto}}
.topbar{{
  position:fixed; top:10px; left:14px; right:14px; max-width:860px; margin:0 auto; z-index:20;
  display:flex; align-items:center; justify-content:space-between; gap:10px;
  background:rgba(255,255,255,.97); backdrop-filter:blur(8px);
  border:1px solid var(--line); border-radius:16px; padding:12px 16px;
  box-shadow:0 6px 20px rgba(15,23,42,.08);
}}
.brand-wrap{{display:flex;align-items:center;gap:10px;min-width:0}}
.brand-title{{margin:0;font-size:17px;font-weight:800;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.pill{{
  background:#eff6ff; color:var(--brand); border:1px solid #bfdbfe;
  padding:5px 10px; border-radius:999px; font-size:12px; font-weight:800; font-variant-numeric:tabular-nums;
}}
.btn{{
  border:1px solid transparent; border-radius:11px; padding:8px 13px;
  font-weight:700; font-size:14px; cursor:pointer; text-decoration:none;
  display:inline-flex; align-items:center; justify-content:center; gap:6px;
}}
.btn-ghost{{background:#f8fafc;color:var(--ink);border-color:var(--line)}}
.btn-primary{{background:var(--brand);color:var(--brand-ink)}}
.btn-success{{background:var(--ok);color:#fff}}
.btn-danger{{background:var(--bad-bg);color:var(--bad);border-color:#fecaca}}
.btn:disabled{{opacity:.45;cursor:not-allowed}}
.panel{{
  background:var(--surface); border:1px solid var(--line); border-radius:18px;
  padding:20px; box-shadow:0 6px 24px rgba(15,23,42,.05);
}}
.toolbar{{display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin-bottom:16px}}
.search{{flex:1;min-width:220px;padding:10px 14px;border:1px solid var(--line);border-radius:12px;font-size:14px;background:#f8fafc}}
.stats-strip{{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:14px}}
.stat{{background:#f8fafc;border:1px solid var(--line);border-radius:12px;padding:10px 14px;font-size:13px;color:var(--muted)}}
.stat strong{{color:var(--ink);font-size:15px}}
.test-card{{
  display:flex;align-items:center;justify-content:space-between;gap:14px;
  padding:15px 18px;border:1px solid var(--line);border-radius:14px;background:#fff;margin-bottom:10px;
}}
.q-head{{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:10px;flex-wrap:wrap}}
.actions-bar{{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px}}
.progress{{height:7px;background:#e2e8f0;border-radius:999px;overflow:hidden;margin-bottom:16px}}
.progress > div{{height:100%;background:var(--brand);transition:width .2s}}
.q-text{{font-size:19px;font-weight:700;line-height:1.7;margin-bottom:16px}}
.opt{{
  display:flex;align-items:flex-start;gap:10px;width:100%;text-align:left;
  padding:13px 15px;margin-bottom:9px;border:1.5px solid var(--line);
  border-radius:13px;background:#fff;font-size:15px;line-height:1.5;cursor:pointer;
}}
.opt:disabled{{cursor:default}}
.opt.correct{{border-color:var(--ok);background:var(--ok-bg);color:var(--ok);font-weight:700}}
.opt.wrong{{border-color:var(--bad);background:var(--bad-bg);color:var(--bad)}}
.opt-key{{
  min-width:24px;height:24px;border-radius:7px;background:#f1f5f9;
  color:var(--muted);font-size:12px;font-weight:800;display:inline-flex;align-items:center;justify-content:center;
}}
.exp{{margin-top:12px;padding:12px 14px;border-radius:12px;background:#f8fafc;border-left:4px solid var(--brand);font-size:14px}}
.nav-row{{display:flex;gap:10px;margin-top:16px}}
.nav-row .btn{{flex:1;padding:12px}}
.palette{{display:flex;flex-wrap:wrap;gap:6px;margin-top:16px;padding-top:14px;border-top:1px solid var(--line)}}
.dot{{width:32px;height:32px;border-radius:8px;border:1px solid var(--line);background:#fff;font-size:12px;font-weight:700;cursor:pointer}}
.dot.ok{{background:var(--ok-bg);border-color:#6ee7b7;color:var(--ok)}}
.dot.bad{{background:var(--bad-bg);border-color:#fca5a5;color:var(--bad)}}
.dot.active{{background:var(--brand);color:#fff;border-color:var(--brand)}}
.score-hero{{text-align:center;padding:24px 16px;border:1px solid var(--line);border-radius:16px;background:#f8fafc;margin-bottom:18px}}
.score-val{{font-size:40px;font-weight:900;color:var(--brand)}}
.modal-bg{{
  position:fixed;inset:0;background:rgba(15,23,42,.5);display:none;align-items:center;justify-content:center;padding:16px;z-index:50;
}}
.modal-bg.open{{display:flex}}
.modal{{background:#fff;border-radius:16px;padding:20px;max-width:520px;width:100%;max-height:85vh;overflow:auto}}
.chips{{display:flex;flex-wrap:wrap;gap:8px;margin:10px 0 14px}}
.chip{{padding:6px 12px;border-radius:999px;border:1px solid var(--line);background:#f8fafc;font-size:13px;cursor:pointer}}
.chip.active{{background:#eff6ff;border-color:var(--brand);color:var(--brand);font-weight:700}}
.toast{{
  position:fixed;bottom:20px;left:50%;transform:translateX(-50%);background:#0f172a;color:#fff;
  padding:10px 16px;border-radius:999px;font-size:13px;font-weight:700;display:none;z-index:60;
}}
.muted{{color:var(--muted);font-size:14px}}
</style>
</head>
<body>
<div class="wrap">
  <div class="topbar">
    <div class="brand-wrap">
      <a class="btn btn-ghost" href="/">Home</a>
      <h1 class="brand-title">CA Blockbuster Quiz</h1>
    </div>
    <div style="display:flex;align-items:center;gap:8px">
      <span id="timer" class="pill" style="display:none"></span>
      <button id="jumpBtn" class="btn btn-ghost" style="display:none" onclick="openJumpModal()">Grid</button>
      <button id="exitBtn" class="btn btn-danger" style="display:none" onclick="confirmExit()">Exit</button>
    </div>
  </div>
  <div id="app" class="panel">Loading quizzes...</div>
</div>

<div id="modalBg" class="modal-bg" onclick="if(event.target===this)closeModal()">
  <div id="modalCard" class="modal"></div>
</div>
<div id="toast" class="toast"></div>

<script>
const INITIAL_TEST_ID = {initial_test_id};
const tg = window.Telegram && window.Telegram.WebApp;
if (tg) {{ tg.ready(); tg.expand(); }}

const SAVED_KEY = "ca_saved_questions_v1";
const ATTEMPTS_KEY = "ca_attempts_v1";
const PINNED_TAIL_RE = /^(all of the above|none of the above|both a and b|neither a nor b|മുകളിലുള്ളവയെല്ലാം|ഇവയൊന്നുമല്ല)$/i;
const REF_LETTER_RE = /\\b(both|neither)\\s+[a-d]\\s+(and|nor)\\s+[a-d]\\b/i;

let allTests = [];
let session = null;
let timerId = null;
let remainingSec = 0;

function toast(msg) {{
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.style.display = "block";
  clearTimeout(toast._t);
  toast._t = setTimeout(() => {{ el.style.display = "none"; }}, 2200);
}}

function readJson(key, fallback) {{
  try {{ return JSON.parse(localStorage.getItem(key) || "null") ?? fallback; }}
  catch (_) {{ return fallback; }}
}}

function writeJson(key, val) {{
  try {{ localStorage.setItem(key, JSON.stringify(val)); }} catch (_) {{}}
}}

async function fetchWithTimeout(url, timeoutMs = 9000) {{
  const ctrl = new AbortController();
  const id = setTimeout(() => ctrl.abort(), timeoutMs);
  try {{
    return await fetch(url, {{ signal: ctrl.signal }});
  }} finally {{
    clearTimeout(id);
  }}
}}

function stripSingleBracketClue(options) {{
  const reBracket = /\\s*[\\[(][^)\\]]*[A-Za-z][^)\\]]*[\\])]$\\s*/;
  const matches = options.map(o => reBracket.test(o));
  if (matches.filter(Boolean).length === 1) {{
    return options.map(o => o.replace(reBracket, "").trim());
  }}
  return options.slice();
}}

function smartShuffleOptions(rawOptions, correctIdx) {{
  const base = stripSingleBracketClue(rawOptions || []);
  const n = base.length;
  if (n <= 1) return {{ options: base, correctIndex: 0 }};

  const hasRefLetter = base.some(o => REF_LETTER_RE.test(o));
  if (hasRefLetter) {{
    return {{ options: base, correctIndex: Math.max(0, Math.min(n - 1, correctIdx ?? 0)) }};
  }}

  const pinned = [];
  const movable = [];
  base.forEach((text, i) => {{
    const entry = {{ text, wasCorrect: i === correctIdx }};
    if (PINNED_TAIL_RE.test(text.trim())) pinned.push(entry);
    else movable.push(entry);
  }});

  for (let i = movable.length - 1; i > 0; i--) {{
    const j = Math.floor(Math.random() * (i + 1));
    [movable[i], movable[j]] = [movable[j], movable[i]];
  }}

  const combined = movable.concat(pinned);
  const nextCorrect = Math.max(0, combined.findIndex(x => x.wasCorrect));
  return {{ options: combined.map(x => x.text), correctIndex: nextCorrect }};
}}

function stopTimer() {{
  if (timerId) {{ clearInterval(timerId); timerId = null; }}
}}

function startTimer(seconds) {{
  stopTimer();
  remainingSec = Math.max(0, seconds || 0);
  const el = document.getElementById("timer");
  el.style.display = remainingSec > 0 ? "inline-flex" : "none";
  function tick() {{
    const m = Math.floor(remainingSec / 60);
    const s = remainingSec % 60;
    el.textContent = `${{m}}:${{String(s).padStart(2, "0")}}`;
    if (remainingSec <= 0) {{
      stopTimer();
      if (session && !session.isComplete) finishQuiz(true);
      return;
    }}
    remainingSec -= 1;
  }}
  tick();
  timerId = setInterval(tick, 1000);
}}

function setQuizChrome(active) {{
  document.getElementById("jumpBtn").style.display = active ? "inline-flex" : "none";
  document.getElementById("exitBtn").style.display = active ? "inline-flex" : "none";
  if (!active) document.getElementById("timer").style.display = "none";
}}

async function loadTestList(refresh = false) {{
  stopTimer();
  session = null;
  setQuizChrome(false);
  const appEl = document.getElementById("app");
  appEl.innerHTML = "<p class='muted'>Loading practice sets...</p>";
  try {{
    const res = await fetchWithTimeout("/api/quiz/tests" + (refresh ? "?refresh=1" : ""), 9000);
    const data = await res.json();
    allTests = data.tests || [];
    renderTestList("", data.error || "", data.collection || "");
  }} catch (err) {{
    const msg = err && err.name === "AbortError"
      ? "Server took too long to respond (cold start)."
      : "Unable to load quizzes right now.";
    appEl.innerHTML = `<p class='muted'>${{escapeHtml(msg)}}</p><button class="btn btn-primary" onclick="loadTestList(true)">Retry</button>`;
  }}
}}

function renderTestList(query, errorMsg = "", colName = "") {{
  const attempts = readJson(ATTEMPTS_KEY, {{}});
  const saved = readJson(SAVED_KEY, []);
  const q = (query || "").trim().toLowerCase();
  const filtered = q ? allTests.filter(t => t.title.toLowerCase().includes(q)) : allTests;
  const totalQ = allTests.reduce((acc, t) => acc + (t.question_count || 0), 0);

  const cards = filtered.length ? filtered.map(t => {{
    const prev = attempts[t.id];
    const badge = prev ? ` · Best: ${{prev.accuracy}}%` : "";
    return `
      <div class="test-card">
        <div>
          <div style="font-weight:800;font-size:16px">${{escapeHtml(t.title)}}</div>
          <div class="muted">${{t.question_count}} questions · ${{Math.max(1, Math.round((t.question_count * 30) / 60))}} min${{badge}}</div>
        </div>
        <button class="btn btn-primary" onclick="startQuiz('${{encodeURIComponent(t.id)}}')">${{prev ? "Reattempt" : "Start"}}</button>
      </div>
    `;
  }}).join("") : `<p class='muted'>${{errorMsg ? "Error: " + escapeHtml(errorMsg) : "No matching quiz sets."}}</p>`;

  document.getElementById("app").innerHTML = `
    <div class="stats-strip">
      <div class="stat"><strong>${{allTests.length}}</strong> sets</div>
      <div class="stat"><strong>${{totalQ}}</strong> questions</div>
      <div class="stat"><strong>${{saved.length}}</strong> saved</div>
    </div>
    <div class="toolbar">
      <input id="searchInput" class="search" type="search" placeholder="Search quiz set..." value="${{escapeHtml(query)}}">
      <button class="btn btn-ghost" onclick="loadTestList(true)">Refresh</button>
      <button class="btn btn-ghost" onclick="openSavedModal()">Saved</button>
    </div>
    <div>${{cards}}</div>
  `;
  const input = document.getElementById("searchInput");
  input.addEventListener("input", () => renderTestList(input.value, errorMsg, colName));
}}

async function startQuiz(encodedId) {{
  const testId = decodeURIComponent(encodedId);
  const cacheKey = "ca_quiz_cache_" + testId;
  const cached = readJson(cacheKey, null);
  const appEl = document.getElementById("app");
  appEl.innerHTML = "<p class='muted'>Loading quiz...</p>";

  try {{
    let payload = cached;
    if (!payload || !payload.questions || !payload.questions.length) {{
      const res = await fetchWithTimeout(`/api/quiz/test/${{encodeURIComponent(testId)}}`, 9000);
      if (!res.ok) {{ appEl.innerHTML = "<p class='muted'>Quiz not found.</p>"; return; }}
      payload = await res.json();
      if (payload.questions && payload.questions.length) writeJson(cacheKey, payload);
    }}

    const qs = payload.questions || [];
    if (!qs.length) {{ appEl.innerHTML = "<p class='muted'>No questions found for this quiz.</p>"; return; }}

    const attempts = readJson(ATTEMPTS_KEY, {{}});
    const prepared = qs.map((q, idx) => {{
      const shuf = smartShuffleOptions(q.options || [], q.answer_index ?? 0);
      return {{
        id: `${{testId}}_${{idx}}`,
        question: q.question || "",
        options: shuf.options,
        correctOptionIndex: shuf.correctIndex,
        explanation: q.explanation || "",
        day: q.day || payload.title || "",
      }};
    }});

    session = {{
      testId,
      title: payload.title || testId,
      isReattempt: Boolean(attempts[testId]),
      questions: prepared,
      questionResults: new Array(prepared.length).fill(null),
      currentIndex: 0,
      isComplete: false,
      timeExpired: false,
    }};

    setQuizChrome(true);
    startTimer(prepared.length * 30);
    renderQuestion();
  }} catch (_) {{
    appEl.innerHTML = "<p class='muted'>Failed to load quiz.</p><button class='btn btn-primary' onclick='loadTestList(true)'>Back to Sets</button>";
  }}
}}

function renderQuestion() {{
  const q = session.questions[session.currentIndex];
  const saved = readJson(SAVED_KEY, []);
  const isSaved = saved.some(x => x.id === q.id);
  const res = session.questionResults[session.currentIndex];
  const isAnswered = res !== null;
  const letters = ["A", "B", "C", "D", "E"];
  const pct = Math.round(((session.currentIndex + 1) / session.questions.length) * 100);

  const optsHtml = q.options.map((opt, idx) => {{
    let cls = "opt";
    if (isAnswered) {{
      if (idx === q.correctOptionIndex) cls += " correct";
      else if (idx === res.selectedIndex && !res.isCorrect) cls += " wrong";
    }}
    return `<button class="${{cls}}" ${{isAnswered ? "disabled" : ""}} onclick="selectOption(${{idx}})">
      <span class="opt-key">${{letters[idx] || idx + 1}}</span><span>${{escapeHtml(opt)}}</span>
    </button>`;
  }}).join("");

  const expHtml = isAnswered && q.explanation
    ? `<div class="exp"><strong>Explanation:</strong> ${{escapeHtml(q.explanation)}}</div>` : "";

  document.getElementById("app").innerHTML = `
    <div class="q-head">
      <span class="pill">${{escapeHtml(session.title)}}</span>
      <span class="pill">${{session.currentIndex + 1}} / ${{session.questions.length}}</span>
    </div>
    <div class="actions-bar">
      <button class="btn btn-ghost" onclick="copyQuestion()">Copy Question</button>
      <button class="btn btn-ghost" onclick="toggleSave()">${{isSaved ? "Saved" : "Save"}}</button>
      <button class="btn btn-ghost" onclick="openReportModal()">Report</button>
    </div>
    <div class="progress"><div style="width:${{pct}}%"></div></div>
    <div class="q-text">${{session.currentIndex + 1}}. ${{escapeHtml(q.question)}}</div>
    <div>${{optsHtml}}</div>
    ${{expHtml}}
    <div class="nav-row">
      <button class="btn btn-ghost" onclick="previousQuestion()" ${{session.currentIndex === 0 ? "disabled" : ""}}>Previous</button>
      <button class="btn btn-primary" onclick="nextQuestion()">${{session.currentIndex === session.questions.length - 1 ? "Finish" : "Next"}}</button>
    </div>
  `;
}}

function selectOption(idx) {{
  const res = session.questionResults[session.currentIndex];
  if (res !== null) return;
  const q = session.questions[session.currentIndex];
  session.questionResults[session.currentIndex] = {{
    selectedIndex: idx,
    isCorrect: idx === q.correctOptionIndex,
    unanswered: false,
  }};
  renderQuestion();
}}

function nextQuestion() {{
  if (session.currentIndex >= session.questions.length - 1) {{ finishQuiz(false); return; }}
  session.currentIndex += 1;
  renderQuestion();
}}

function previousQuestion() {{
  if (session.currentIndex > 0) {{ session.currentIndex -= 1; renderQuestion(); }}
}}

function jumpToQuestion(idx) {{
  closeModal();
  session.currentIndex = idx;
  renderQuestion();
}}

function copyQuestion() {{
  const q = session.questions[session.currentIndex];
  navigator.clipboard?.writeText(q.question || "");
  toast("Question copied");
}}

function toggleSave() {{
  const q = session.questions[session.currentIndex];
  const saved = readJson(SAVED_KEY, []);
  const idx = saved.findIndex(x => x.id === q.id);
  if (idx >= 0) {{ saved.splice(idx, 1); toast("Removed from saved"); }}
  else {{ saved.unshift({{ id: q.id, day: q.day, title: session.title, question: q.question, options: q.options, correctOptionIndex: q.correctOptionIndex }}); toast("Question saved"); }}
  writeJson(SAVED_KEY, saved);
  renderQuestion();
}}

function openSavedModal() {{
  const saved = readJson(SAVED_KEY, []);
  const items = saved.length ? saved.map(s => `
    <div style="border:1px solid var(--line);border-radius:12px;padding:12px;margin-bottom:8px">
      <div class="muted">${{escapeHtml(s.title || s.day || "")}}</div>
      <div style="font-weight:700">${{escapeHtml(s.question)}}</div>
      <div style="color:var(--ok);font-size:13px;margin-top:4px">Answer: ${{escapeHtml((s.options || [])[s.correctOptionIndex] || "")}}</div>
    </div>
  `).join("") : "<p class='muted'>No saved questions yet.</p>";
  openModal(`<h3>Saved Questions</h3>${{items}}<button class="btn btn-ghost" onclick="closeModal()">Close</button>`);
}}

function openReportModal() {{
  const q = session.questions[session.currentIndex];
  const reasons = ["Wrong answer", "Typo in Malayalam", "Unclear options", "Missing explanation"];
  const chips = reasons.map((r, i) => `<button type="button" class="chip ${{i===0?"active":""}}" onclick="selectChip(this)">${{r}}</button>`).join("");
  openModal(`
    <h3>Report Question</h3>
    <div class="muted">${{escapeHtml(session.title)}} · Q${{session.currentIndex + 1}}</div>
    <div class="chips" id="reportChips">${{chips}}</div>
    <textarea id="reportNote" class="search" style="width:100%;min-height:70px" placeholder="Optional note..."></textarea>
    <div style="display:flex;gap:8px;margin-top:12px">
      <button class="btn btn-primary" onclick="sendReport()">Copy &amp; Open Telegram</button>
      <button class="btn btn-ghost" onclick="closeModal()">Cancel</button>
    </div>
  `);
}}

function selectChip(el) {{
  document.querySelectorAll("#reportChips .chip").forEach(c => c.classList.remove("active"));
  el.classList.add("active");
}}

function sendReport() {{
  const q = session.questions[session.currentIndex];
  const reason = document.querySelector("#reportChips .chip.active")?.textContent || "Issue";
  const note = document.getElementById("reportNote")?.value || "";
  const text = [
    `Quiz: ${{session.title}}`,
    `Day: ${{q.day || "-"}}`,
    `Reason: ${{reason}}`,
    `Q: ${{q.question}}`,
    `Options: ${{q.options.join(" | ")}}`,
    `Marked: ${{q.options[q.correctOptionIndex] || ""}}`,
    note ? `Note: ${{note}}` : "",
  ].filter(Boolean).join("\\n");
  navigator.clipboard?.writeText(text);
  closeModal();
  toast("Report copied — opening Telegram");
  window.open("https://t.me/Altruist786", "_blank", "noopener");
}}

function openJumpModal() {{
  const dots = session.questions.map((r, i) => {{
    const st = session.questionResults[i];
    const cls = i === session.currentIndex ? "active" : (st ? (st.isCorrect ? "ok" : "bad") : "");
    return `<button class="dot ${{cls}}" onclick="jumpToQuestion(${{i}})">${{i + 1}}</button>`;
  }}).join("");
  openModal(`
    <h3>Jump to Question</h3>
    <div class="palette" style="border:0;padding:0;margin:0 0 14px">${{dots}}</div>
    <div style="display:flex;gap:8px">
      <button class="btn btn-success" onclick="closeModal();finishQuiz(false)">Finish Now</button>
      <button class="btn btn-ghost" onclick="closeModal()">Cancel</button>
    </div>
  `);
}}

function confirmExit() {{
  openModal(`
    <h3>Exit Quiz?</h3>
    <p class="muted">Timer will stop and current progress will be cleared.</p>
    <div style="display:flex;gap:8px;margin-top:12px">
      <button class="btn btn-danger" onclick="closeModal();loadTestList()">Exit</button>
      <button class="btn btn-ghost" onclick="closeModal()">Stay</button>
    </div>
  `);
}}

function finishQuiz(timeExpired) {{
  stopTimer();
  session.isComplete = true;
  session.timeExpired = timeExpired;
  setQuizChrome(false);

  let correctCount = 0;
  session.questionResults = session.questions.map((q, i) => {{
    const prev = session.questionResults[i];
    if (!prev) return {{ selectedIndex: -1, isCorrect: false, unanswered: true }};
    if (prev.isCorrect) correctCount += 1;
    return prev;
  }});

  const total = session.questions.length;
  const accuracy = total ? (correctCount / total) * 100 : 0;
  const stars = accuracy >= 90 ? 3 : accuracy >= 60 ? 2 : accuracy >= 40 ? 1 : 0;
  const points = correctCount * 10;

  if (!session.isReattempt) {{
    const attempts = readJson(ATTEMPTS_KEY, {{}});
    attempts[session.testId] = {{ correctCount, total, accuracy: Math.round(accuracy), stars, points }};
    writeJson(ATTEMPTS_KEY, attempts);
  }}

  const reviewHtml = session.questions.map((q, i) => {{
    const r = session.questionResults[i];
    const opts = q.options.map((opt, idx) => {{
      let cls = "opt";
      if (idx === q.correctOptionIndex) cls += " correct";
      else if (!r.unanswered && idx === r.selectedIndex) cls += " wrong";
      return `<div class="${{cls}}">${{escapeHtml(opt)}}</div>`;
    }}).join("");
    const exp = q.explanation ? `<div class="exp">${{escapeHtml(q.explanation)}}</div>` : "";
    return `<div class="panel" style="margin-bottom:12px"><div class="q-text">${{i + 1}}. ${{escapeHtml(q.question)}}</div>${{opts}}${{exp}}</div>`;
  }}).join("");

  document.getElementById("app").innerHTML = `
    <div class="score-hero">
      <div class="muted">${{escapeHtml(session.title)}}${{timeExpired ? " · Time up" : ""}}</div>
      <div class="score-val">${{correctCount}} / ${{total}}</div>
      <div class="muted" style="margin-top:6px">Accuracy: ${{accuracy.toFixed(1)}}% · Stars: ${{"★".repeat(stars) + "☆".repeat(3 - stars)}} · Points: ${{points}}</div>
      <div style="margin-top:14px;display:flex;gap:10px;justify-content:center;flex-wrap:wrap">
        <button class="btn btn-primary" onclick="startQuiz('${{encodeURIComponent(session.testId)}}')">Reattempt</button>
        <button class="btn btn-ghost" onclick="loadTestList()">All Sets</button>
      </div>
    </div>
    ${{reviewHtml}}
  `;
}}

function openModal(htmlStr) {{
  document.getElementById("modalCard").innerHTML = htmlStr;
  document.getElementById("modalBg").classList.add("open");
}}
function closeModal() {{ document.getElementById("modalBg").classList.remove("open"); }}
function escapeHtml(str) {{
  return String(str || "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
}}

if (INITIAL_TEST_ID) startQuiz(encodeURIComponent(INITIAL_TEST_ID));
else loadTestList();
</script>
</body>
</html>"""


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    app.run(host="0.0.0.0", port=port)
