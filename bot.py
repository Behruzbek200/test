import os
import io
import re
import json
import html
import time
import sqlite3
import threading
from urllib.parse import quote_plus
from concurrent.futures import ThreadPoolExecutor, FIRST_COMPLETED, wait

import httpx
from bs4 import BeautifulSoup
from flask import Flask, request
import telebot
from telebot import types

# ==========================================
# 1. RENDER SOZLAMALARI
# ==========================================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "").strip().rstrip("/")
CACHE_CHANNEL_ID = os.environ.get("CACHE_CHANNEL_ID", "").strip()
PORT = int(os.environ.get("PORT", 10000))
DB_PATH = "music_cache.db"

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN kiritilmagan!")

bot = telebot.TeleBot(BOT_TOKEN, threaded=True, num_threads=32)
app = Flask(__name__)

HTTP = httpx.Client(
    http2=True,
    timeout=httpx.Timeout(8.0, connect=2.5),
    limits=httpx.Limits(max_connections=60, max_keepalive_connections=30),
    headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/127.0.0.0 Safari/537.36",
        "Accept-Language": "uz,ru;q=0.9,en;q=0.8"
    },
    follow_redirects=True
)

POOL = ThreadPoolExecutor(max_workers=32)
BOT_USER = None

def get_bot_user() -> str:
    global BOT_USER
    if not BOT_USER:
        BOT_USER = bot.get_me().username or "bot"
    return BOT_USER

# ==========================================
# 2. RAM + SQLITE (WAL) KESH
# ==========================================
LOCK = threading.RLock()
FILE_CACHE = {}     # { cache_key: (file_id, title, performer) }
TITLE_CACHE = {}    # { norm_title: (file_id, title, performer) }
QUERY_CACHE = {}    # { query: (ts, items) }
SESSIONS = {}       # { user_id: {"q": str, "items": list} }

def norm(s: str) -> str:
    return " ".join(re.sub(r"[^a-zA-Z0-9а-яА-ЯёЁўқғҳЎҚҒҲ\s]", " ", (s or "").lower()).split())

def safe_filename(artist: str, title: str) -> str:
    full = f"{artist} - {title}" if artist else title
    cleaned = re.sub(r'[\\/*?:"<>|\r\n]+', "", full).strip()
    return f"{cleaned[:60]}.mp3" if cleaned else "music.mp3"

def init_sqlite():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS audio_cache (
            cache_key TEXT PRIMARY KEY,
            file_id TEXT NOT NULL,
            title TEXT,
            performer TEXT
        );
    """)
    conn.commit()
    with LOCK:
        for ck, fid, ttl, perf in conn.execute("SELECT cache_key, file_id, title, performer FROM audio_cache"):
            FILE_CACHE[ck] = (fid, ttl or "Audio", perf or "")
            if ttl:
                TITLE_CACHE[norm(f"{perf} {ttl}")] = (fid, ttl, perf or "")
    conn.close()
    print(f"✅ Kesh yuklandi: {len(FILE_CACHE)} ta to'liq MP3.")

def get_cached(ck: str, full_title: str = ""):
    with LOCK:
        if ck in FILE_CACHE:
            return FILE_CACHE[ck]
        tk = norm(full_title)
        if tk and tk in TITLE_CACHE:
            return TITLE_CACHE[tk]
    return None

def save_cached(ck: str, file_id: str, title: str, performer: str):
    with LOCK:
        FILE_CACHE[ck] = (file_id, title, performer)
        tk = norm(f"{performer} {title}")
        if tk:
            TITLE_CACHE[tk] = (file_id, title, performer)

    def _bg():
        try:
            conn = sqlite3.connect(DB_PATH, timeout=10)
            conn.execute(
                "INSERT INTO audio_cache (cache_key, file_id, title, performer) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(cache_key) DO UPDATE SET file_id = excluded.file_id",
                (ck, file_id, title, performer)
            )
            conn.commit()
            conn.close()
        except Exception:
            pass
    threading.Thread(target=_bg, daemon=True).start()

# ==========================================
# 3. FAQAT TO'LIQ QO'SHIQ MANBALARI (30s PREVIEW YO'Q!)
# ==========================================
def _src_hitmotop(query: str, limit: int = 20):
    for host in ("https://rus.hitmotop.com", "https://uz.hitmotop.com"):
        try:
            r = HTTP.get(f"{host}/search?q={quote_plus(query)}", timeout=2.5)
            if r.status_code != 200:
                continue
            soup = BeautifulSoup(r.text, "html.parser")
            out = []
            for el in soup.select("li.tracks__item[data-musmeta]")[:limit]:
                meta = json.loads(el.get("data-musmeta", "{}"))
                mp3 = meta.get("url")
                if not mp3 or not mp3.startswith("http"):
                    continue
                artist = (meta.get("artist") or "").strip()
                title = (meta.get("title") or "").strip()
                if not title and artist:
                    title, artist = artist, ""
                full = f"{artist} - {title}" if artist and title else (title or query)
                dur_el = el.select_one(".track__fulltime")
                dur = f" {dur_el.get_text(strip=True)}" if dur_el else ""
                out.append({
                    "title": full,
                    "raw_title": title or full,
                    "performer": artist,
                    "url": mp3,
                    "duration": dur,
                    "referer": f"{host}/"
                })
            if out:
                return out
        except Exception:
            continue
    return []

def _src_jiosaavn(query: str, limit: int = 15):
    for ep in (
        f"https://saavn.dev/api/search/songs?query={quote_plus(query)}&limit={limit}",
        f"https://jiosaavn-api-privatecvc2.vercel.app/search/songs?query={quote_plus(query)}&limit={limit}"
    ):
        try:
            r = HTTP.get(ep, timeout=2.2)
            if r.status_code != 200:
                continue
            rows = ((r.json().get("data") or {}).get("results")) or []
            out = []
            for s in rows:
                sec = int(s.get("duration") or 0)
                if sec and sec < 45:  # 45 soniyadan qisqa previewlarni o'tkazib yuboramiz
                    continue
                dl = s.get("downloadUrl") or []
                if not dl:
                    continue
                mp3 = dl[-1].get("url") or dl[-1].get("link")
                if not mp3:
                    continue
                title = html.unescape(s.get("name") or query).strip()
                artists = s.get("artists", {}).get("primary") or []
                perf = html.unescape(str(artists[0].get("name") if artists else s.get("primaryArtists", ""))).strip()
                m, sc = divmod(sec, 60)
                full = f"{perf} - {title}" if perf else title
                out.append({
                    "title": full,
                    "raw_title": title,
                    "performer": perf,
                    "url": mp3,
                    "duration": f" {m}:{sc:02d}" if sec else "",
                    "referer": ""
                })
            if out:
                return out
        except Exception:
            continue
    return []

def _src_mp3party(query: str, limit: int = 15):
    try:
        r = HTTP.get(f"https://mp3party.net/search?q={quote_plus(query)}", timeout=2.5)
        if r.status_code != 200:
            return []
        soup = BeautifulSoup(r.text, "html.parser")
        out = []
        for el in soup.select(".track, .song-item")[:limit]:
            a_el = el.select_one("[data-js-url], a[href$='.mp3']")
            if not a_el:
                continue
            mp3 = a_el.get("data-js-url") or a_el.get("href")
            if not mp3 or not mp3.startswith("http"):
                continue
            title_el = el.select_one(".track__title, .song-name")
            art_el = el.select_one(".track__artist, .artist-name")
            title = title_el.get_text(strip=True) if title_el else query
            perf = art_el.get_text(strip=True) if art_el else ""
            full = f"{perf} - {title}" if perf else title
            out.append({
                "title": full,
                "raw_title": title,
                "performer": perf,
                "url": mp3,
                "duration": "",
                "referer": "https://mp3party.net/"
            })
        return out
    except Exception:
        return []

def search_always_10(query: str):
    clean = " ".join(query.strip().split())
    qk = clean.lower()
    now = time.time()
    if qk in QUERY_CACHE and (now - QUERY_CACHE[qk][0] < 1800):
        return QUERY_CACHE[qk][1]

    f1 = POOL.submit(_src_hitmotop, clean, 20)
    f2 = POOL.submit(_src_jiosaavn, clean, 15)
    f3 = POOL.submit(_src_mp3party, clean, 15)

    pending = {f1, f2, f3}
    collected = []
    seen = set()

    while pending:
        done, pending = wait(pending, timeout=2.4, return_when=FIRST_COMPLETED)
        if not done:
            break
        for fut in done:
            try:
                for it in (fut.result() or []):
                    nk = norm(it["title"])
                    if nk and nk not in seen:
                        seen.add(nk)
                        collected.append(it)
            except Exception:
                pass
        if len(collected) >= 10:
            break

    # Agar 10 tadan kam chiqsa (masalan xato yozilgan so'zda) — asosiy so'z bilan 10 taga to'ldiramiz
    if len(collected) < 10:
        words = [w for w in clean.split() if len(w) >= 3]
        if words:
            fallback_q = words[0]
            extra = _src_hitmotop(fallback_q, 15) or _src_jiosaavn(fallback_q, 15)
            for it in extra:
                nk = norm(it["title"])
                if nk and nk not in seen:
                    seen.add(nk)
                    collected.append(it)
                if len(collected) >= 10:
                    break

    res = collected[:20]
    if res:
        QUERY_CACHE[qk] = (now, res)
    return res

# ==========================================
# 4. TO'LIQ MP3 NI CHIROYLI NOM BILAN YUBORISH (0.2s - 0.4s)
# ==========================================
def _fetch_mp3_bytes(item: dict) -> bytes | None:
    headers = {}
    if item.get("referer"):
        headers["Referer"] = item["referer"]
    r = HTTP.get(item["url"], headers=headers, timeout=10.0)
    if r.status_code == 200 and len(r.content) > 40_000:
        return r.content
    return None

def _prefetch_worker(item: dict):
    ck = f"mp3:{item['url']}"
    if get_cached(ck, item["title"]) or not CACHE_CHANNEL_ID:
        return
    try:
        data = _fetch_mp3_bytes(item)
        if data:
            bio = io.BytesIO(data)
            bio.name = safe_filename(item["performer"], item["raw_title"])
            sent = bot.send_audio(
                int(CACHE_CHANNEL_ID), bio,
                title=item["raw_title"],
                performer=item["performer"] or None
            )
            if sent and sent.audio:
                save_cached(ck, sent.audio.file_id, item["raw_title"], item["performer"])
    except Exception:
        pass

def prefetch_top(items: list):
    if not CACHE_CHANNEL_ID:
        return
    for it in items[:3]:
        POOL.submit(_prefetch_worker, it)

def send_full_mp3(chat_id: int, item: dict):
    t0 = time.time()
    url = item["url"]
    raw_title = item["raw_title"]
    perf = item["performer"] or None
    cap = f"📥 @{html.escape(get_bot_user())}"
    ck = f"mp3:{url}"

    # 1. Keshdan (0.02s)
    hit = get_cached(ck, item["title"])
    if hit:
        fid, c_title, c_perf = hit
        bot.send_audio(chat_id, fid, title=c_title, performer=c_perf or None, caption=cap, parse_mode="HTML")
        print(f"⚡ CACHE ({time.time() - t0:.3f}s): {c_title}")
        return

    # 2. Har doim BytesIO + aniq fayl nomi bilan yuboramiz (xesh nom chiqmasligi uchun!)
    try:
        data = _fetch_mp3_bytes(item)
        if data:
            bio = io.BytesIO(data)
            bio.name = safe_filename(item["performer"], raw_title)
            sent = bot.send_audio(
                chat_id,
                bio,
                title=raw_title,
                performer=perf,
                caption=cap,
                parse_mode="HTML",
                timeout=30
            )
            if sent and sent.audio:
                save_cached(ck, sent.audio.file_id, raw_title, item["performer"])
            print(f"⚡ FULL MP3 ({time.time() - t0:.2f}s): {bio.name}")
            return
    except Exception as e:
        print(f"❌ MP3 yuklash xato: {e}")

    bot.send_message(chat_id, "❌ <b>Qo'shiqni yuklab bo'lmadi.</b>", parse_mode="HTML")

# ==========================================
# 5. HANDLERLAR (HAR DOIM 10 TA VARIANT)
# ==========================================
@bot.message_handler(commands=["start"])
def start_cmd(m: types.Message):
    u = html.escape(get_bot_user())
    mk = types.InlineKeyboardMarkup()
    mk.add(
        types.InlineKeyboardButton(text="🔥 TOP Qo'shiqlar", callback_data="top"),
        types.InlineKeyboardButton(text="GURUHGA QO'SHISH ⤴️", url=f"https://t.me/{u}?startgroup=true")
    )
    bot.send_message(
        m.chat.id,
        f"⚡ <b>@{u}</b> — To'liq MP3 qo'shiqlar boti!\n\nQo'shiq nomi yoki ijrochini yozing:",
        reply_markup=mk,
        parse_mode="HTML"
    )

def build_ui(uid: int, page: int = 0):
    sess = SESSIONS.get(uid)
    if not sess:
        return None, None
    items = sess["items"]
    pages = max(1, (len(items) + 9) // 10)
    page = max(0, min(page, pages - 1))
    start = page * 10
    chunk = items[start:start + 10]

    lines = [f"<b>{start + i + 1}. {html.escape(x['title'])}</b>{x['duration']}" for i, x in enumerate(chunk)]
    text = f"🔎 <b>{html.escape(sess['q'])}</b>\n\n" + "\n".join(lines)

    mk = types.InlineKeyboardMarkup(row_width=5)
    mk.add(*[types.InlineKeyboardButton(text=str(i + 1), callback_data=f"p:{page}:{i}") for i in range(len(chunk))])
    if pages > 1:
        mk.add(
            types.InlineKeyboardButton(text="⬅️", callback_data=f"pg:{(page - 1) % pages}"),
            types.InlineKeyboardButton(text="❌", callback_data="x"),
            types.InlineKeyboardButton(text="➡️", callback_data=f"pg:{(page + 1) % pages}")
        )
    else:
        mk.add(types.InlineKeyboardButton(text="❌", callback_data="x"))
    return text, mk

@bot.message_handler(commands=["top"])
def top_cmd(m: types.Message):
    items = search_always_10("uzbek hit 2026")
    if items:
        SESSIONS[m.from_user.id] = {"q": "🔥 TOP Qo'shiqlar", "items": items}
        txt, mk = build_ui(m.from_user.id, 0)
        bot.send_message(m.chat.id, txt, reply_markup=mk, parse_mode="HTML")
        prefetch_top(items)

@bot.callback_query_handler(func=lambda c: c.data == "top")
def top_cb(c: types.CallbackQuery):
    bot.answer_callback_query(c.id)
    items = search_always_10("uzbek hit 2026")
    if items:
        SESSIONS[c.from_user.id] = {"q": "🔥 TOP Qo'shiqlar", "items": items}
        txt, mk = build_ui(c.from_user.id, 0)
        bot.send_message(c.message.chat.id, txt, reply_markup=mk, parse_mode="HTML")
        prefetch_top(items)

@bot.message_handler(func=lambda m: m.text and not m.text.startswith("/"))
def text_search(m: types.Message):
    q = m.text.strip()
    items = search_always_10(q)
    if not items:
        bot.reply_to(m, "❌ <b>Hech narsa topilmadi.</b>", parse_mode="HTML")
        return
    SESSIONS[m.from_user.id] = {"q": q, "items": items}
    txt, mk = build_ui(m.from_user.id, 0)
    bot.reply_to(m, txt, reply_markup=mk, parse_mode="HTML")
    prefetch_top(items)

@bot.callback_query_handler(func=lambda c: c.data.startswith("pg:"))
def pg_cb(c: types.CallbackQuery):
    txt, mk = build_ui(c.from_user.id, int(c.data.split(":")[1]))
    if txt:
        try:
            bot.edit_message_text(txt, c.message.chat.id, c.message.message_id, reply_markup=mk, parse_mode="HTML")
        except Exception:
            pass
    bot.answer_callback_query(c.id)

@bot.callback_query_handler(func=lambda c: c.data == "x")
def close_cb(c: types.CallbackQuery):
    try:
        bot.delete_message(c.message.chat.id, c.message.message_id)
    except Exception:
        pass

@bot.callback_query_handler(func=lambda c: c.data.startswith("p:"))
def pick_cb(c: types.CallbackQuery):
    uid = c.from_user.id
    _, pg_s, idx_s = c.data.split(":")
    sess = SESSIONS.get(uid)
    if not sess:
        bot.answer_callback_query(c.id, "❌ Eskirgan.", show_alert=True)
        return
    idx = int(pg_s) * 10 + int(idx_s)
    if idx >= len(sess["items"]):
        return
    bot.answer_callback_query(c.id, "⚡")
    send_full_mp3(c.message.chat.id, sess["items"][idx])

# ==========================================
# 6. FLASK WEBHOOK
# ==========================================
@app.route("/", methods=["GET"])
def health():
    return "OK", 200

@app.route(f"/{BOT_TOKEN}", methods=["POST"])
def webhook():
    update = telebot.types.Update.de_json(request.get_data().decode("utf-8"))
    bot.process_new_updates([update])
    return "OK", 200

init_sqlite()

if WEBHOOK_URL:
    bot.remove_webhook()
    time.sleep(0.5)
    bot.set_webhook(url=f"{WEBHOOK_URL}/{BOT_TOKEN}")
    print(f"🚀 Webhook tayyor: {WEBHOOK_URL}")

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=PORT)
