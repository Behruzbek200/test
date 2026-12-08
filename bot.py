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

# HTTP/2 + Keep-Alive: ulanishni qayta ochmasdan 0.2s da javob oladi
HTTP = httpx.Client(
    http2=True,
    timeout=httpx.Timeout(6.0, connect=1.5),
    limits=httpx.Limits(max_connections=80, max_keepalive_connections=40, keepalive_expiry=60.0),
    headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/127.0.0.0 Safari/537.36",
        "Accept-Language": "uz,ru;q=0.9,en;q=0.8"
    },
    follow_redirects=True
)

POOL = ThreadPoolExecutor(max_workers=40)
BOT_USER = None

def get_bot_user() -> str:
    global BOT_USER
    if not BOT_USER:
        BOT_USER = bot.get_me().username or "bot"
    return BOT_USER

# ==========================================
# 2. RAM + SQLITE (WAL) KESH (0.02s)
# ==========================================
LOCK = threading.RLock()
FILE_CACHE = {}     # { cache_key: (file_id, title, performer, dur_sec, size_mb) }
TITLE_CACHE = {}    # { norm_title: (file_id, title, performer, dur_sec, size_mb) }
QUERY_CACHE = {}    # { query: (ts, items) }
SESSIONS = {}       # { user_id: {"q": str, "items": list} }

def norm(s: str) -> str:
    return " ".join(re.sub(r"[^a-zA-Z0-9а-яА-ЯёЁўқғҳЎҚҒҲ\s]", " ", (s or "").lower()).split())

def safe_filename(artist: str, title: str) -> str:
    full = f"{artist} - {title}" if artist else title
    cleaned = re.sub(r'[\\/*?:"<>|\r\n]+', "", full).strip()
    return f"{cleaned[:60]}.mp3" if cleaned else "music.mp3"

def parse_dur_to_sec(dur_str: str) -> int:
    try:
        parts = [int(p) for p in dur_str.strip().split(":")]
        if len(parts) == 2:
            return parts[0] * 60 + parts[1]
        if len(parts) == 3:
            return parts[0] * 3600 + parts[1] * 60 + parts[2]
    except Exception:
        pass
    return 0

def format_sec(sec: int) -> str:
    if not sec or sec <= 0:
        return ""
    m, s = divmod(int(sec), 60)
    return f"{m:02d}:{s:02d}"

def init_sqlite():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS audio_cache_v2 (
            cache_key TEXT PRIMARY KEY,
            file_id TEXT NOT NULL,
            title TEXT,
            performer TEXT,
            dur_sec INTEGER DEFAULT 0,
            size_mb TEXT DEFAULT ''
        );
    """)
    conn.commit()
    with LOCK:
        for ck, fid, ttl, perf, dsec, smb in conn.execute("SELECT cache_key, file_id, title, performer, dur_sec, size_mb FROM audio_cache_v2"):
            FILE_CACHE[ck] = (fid, ttl or "Audio", perf or "", int(dsec or 0), smb or "")
            if ttl:
                TITLE_CACHE[norm(f"{perf} {ttl}")] = (fid, ttl, perf or "", int(dsec or 0), smb or "")
    conn.close()
    print(f"✅ Kesh yuklandi: {len(FILE_CACHE)} ta MP3.")

def get_cached(ck: str, full_title: str = ""):
    with LOCK:
        if ck in FILE_CACHE:
            return FILE_CACHE[ck]
        tk = norm(full_title)
        if tk and tk in TITLE_CACHE:
            return TITLE_CACHE[tk]
    return None

def save_cached(ck: str, file_id: str, title: str, performer: str, dur_sec: int, size_mb: str):
    with LOCK:
        FILE_CACHE[ck] = (file_id, title, performer, dur_sec, size_mb)
        tk = norm(f"{performer} {title}")
        if tk:
            TITLE_CACHE[tk] = (file_id, title, performer, dur_sec, size_mb)

    def _bg():
        try:
            conn = sqlite3.connect(DB_PATH, timeout=10)
            conn.execute(
                "INSERT INTO audio_cache_v2 (cache_key, file_id, title, performer, dur_sec, size_mb) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(cache_key) DO UPDATE SET file_id = excluded.file_id",
                (ck, file_id, title, performer, dur_sec, size_mb)
            )
            conn.commit()
            conn.close()
        except Exception:
            pass
    threading.Thread(target=_bg, daemon=True).start()

# ==========================================
# 3. 0.25s ULTRA-FAST QIDIRUV (MINUT + MB BILAN)
# ==========================================
def _src_hitmotop(query: str, limit: int = 20):
    for host in ("https://rus.hitmotop.com", "https://uz.hitmotop.com"):
        try:
            r = HTTP.get(f"{host}/search?q={quote_plus(query)}", timeout=1.6)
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
                dur_raw = dur_el.get_text(strip=True) if dur_el else ""
                dur_sec = parse_dur_to_sec(dur_raw)

                size_el = el.select_one(".track__size")
                size_txt = size_el.get_text(strip=True) if size_el else ""
                if not size_txt and dur_sec > 0:
                    # 320 kbps MP3 taxminiy hajmi (MB)
                    est_mb = round((dur_sec * 320) / 8192, 1)
                    size_txt = f"{est_mb} MB"

                out.append({
                    "title": full,
                    "raw_title": title or full,
                    "performer": artist,
                    "url": mp3,
                    "dur_str": format_sec(dur_sec) or dur_raw,
                    "dur_sec": dur_sec,
                    "size_mb": size_txt,
                    "referer": f"{host}/"
                })
            if out:
                return out
        except Exception:
            continue
    return []

def _src_jiosaavn(query: str, limit: int = 12):
    for ep in (
        f"https://saavn.dev/api/search/songs?query={quote_plus(query)}&limit={limit}",
        f"https://jiosaavn-api-privatecvc2.vercel.app/search/songs?query={quote_plus(query)}&limit={limit}"
    ):
        try:
            r = HTTP.get(ep, timeout=1.5)
            if r.status_code != 200:
                continue
            rows = ((r.json().get("data") or {}).get("results")) or []
            out = []
            for s in rows:
                sec = int(s.get("duration") or 0)
                if sec and sec < 45:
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
                full = f"{perf} - {title}" if perf else title
                est_mb = f"{round((sec * 320) / 8192, 1)} MB" if sec else ""
                out.append({
                    "title": full,
                    "raw_title": title,
                    "performer": perf,
                    "url": mp3,
                    "dur_str": format_sec(sec),
                    "dur_sec": sec,
                    "size_mb": est_mb,
                    "referer": ""
                })
            if out:
                return out
        except Exception:
            continue
    return []

def search_ultra_fast(query: str):
    t0 = time.time()
    clean = " ".join(query.strip().split())
    qk = clean.lower()
    now = time.time()
    if qk in QUERY_CACHE and (now - QUERY_CACHE[qk][0] < 3600):
        return QUERY_CACHE[qk][1]

    f1 = POOL.submit(_src_hitmotop, clean, 20)
    f2 = POOL.submit(_src_jiosaavn, clean, 15)

    pending = {f1, f2}
    collected = []
    seen = set()

    # FIRST-WINS: Birinchi manba javob berishi bilan (0.2s) DARHOL chiqaramiz!
    while pending:
        done, pending = wait(pending, timeout=1.7, return_when=FIRST_COMPLETED)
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
        if len(collected) >= 6:
            break

    # 10 tadan kam bo'lsa asosiy so'z bilan to'ldiramiz
    if len(collected) < 10:
        words = [w for w in clean.split() if len(w) >= 3]
        if words:
            extra = _src_hitmotop(words[0], 15) or _src_jiosaavn(words[0], 15)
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
    print(f"⚡ Qidiruv '{clean}' -> {len(res)} ta ({time.time() - t0:.2f}s)")
    return res

# ==========================================
# 4. ANIMATSIYALI YUKLANISH VA TEZKOR AUDIO PUSH
# ==========================================
def _fetch_mp3_bytes(item: dict) -> bytes | None:
    headers = {}
    if item.get("referer"):
        headers["Referer"] = item["referer"]
    r = HTTP.get(item["url"], headers=headers, timeout=8.0)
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
            real_mb = f"{len(data) / (1024 * 1024):.1f} MB"
            bio = io.BytesIO(data)
            bio.name = safe_filename(item["performer"], item["raw_title"])
            sent = bot.send_audio(
                int(CACHE_CHANNEL_ID), bio,
                title=item["raw_title"],
                performer=item["performer"] or None,
                duration=item["dur_sec"] or None
            )
            if sent and sent.audio:
                save_cached(ck, sent.audio.file_id, item["raw_title"], item["performer"], item["dur_sec"], real_mb)
    except Exception:
        pass

def prefetch_top(items: list):
    if not CACHE_CHANNEL_ID:
        return
    for it in items[:3]:
        POOL.submit(_prefetch_worker, it)

def _run_loading_animation(chat_id: int, msg_id: int, title: str, stop_event: threading.Event):
    frames = [
        f"⏳ <b>Yuklanmoqda...</b>\n🎵 <i>{html.escape(title)}</i>\n<code>[▰▱▱▱▱] 20%</code>",
        f"⏳ <b>Yuklanmoqda...</b>\n🎵 <i>{html.escape(title)}</i>\n<code>[▰▰▱▱▱] 45%</code>",
        f"⏳ <b>Yuklanmoqda...</b>\n🎵 <i>{html.escape(title)}</i>\n<code>[▰▰▰▱▱] 70%</code>",
        f"⚡ <b>Yuborilmoqda...</b>\n🎵 <i>{html.escape(title)}</i>\n<code>[▰▰▰▰▰] 95%</code>",
    ]
    idx = 0
    while not stop_event.wait(0.35):
        idx = (idx + 1) % len(frames)
        try:
            bot.edit_message_text(frames[idx], chat_id, msg_id, parse_mode="HTML")
        except Exception:
            pass

def build_audio_caption(dur_str: str, size_mb: str) -> str:
    meta_parts = []
    if dur_str:
        meta_parts.append(f"⏱ <b>{dur_str}</b>")
    if size_mb:
        meta_parts.append(f"💾 <b>{size_mb}</b>")
    meta_line = "  |  ".join(meta_parts)
    bot_tag = f"📥 @{html.escape(get_bot_user())}"
    return f"{meta_line}\n{bot_tag}" if meta_line else bot_tag

def send_full_mp3_animated(chat_id: int, item: dict):
    t0 = time.time()
    url = item["url"]
    raw_title = item["raw_title"]
    perf = item["performer"] or None
    dur_str = item.get("dur_str", "")
    size_mb = item.get("size_mb", "")
    ck = f"mp3:{url}"

    # 1. Agar keshda yoki Pre-Fetch da tayyor bo'lsa -> 0.03s da animatsiyasiz darhol chiqadi!
    hit = get_cached(ck, item["title"])
    if hit:
        fid, c_title, c_perf, c_dur, c_mb = hit
        cap = build_audio_caption(format_sec(c_dur) or dur_str, c_mb or size_mb)
        bot.send_audio(
            chat_id, fid, title=c_title, performer=c_perf or None,
            duration=c_dur or None, caption=cap, parse_mode="HTML"
        )
        print(f"⚡ CACHE HIT ({time.time() - t0:.3f}s): {c_title}")
        return

    # 2. Keshda bo'lmasa -> Animatsiyali "Yuklanmoqda..." xabarini yoqamiz
    status_msg = None
    stop_anim = threading.Event()
    try:
        status_msg = bot.send_message(
            chat_id,
            f"⏳ <b>Yuklanmoqda...</b>\n🎵 <i>{html.escape(item['title'])}</i>\n<code>[▰▱▱▱▱] 20%</code>",
            parse_mode="HTML"
        )
        threading.Thread(
            target=_run_loading_animation,
            args=(chat_id, status_msg.message_id, item["title"], stop_anim),
            daemon=True
        ).start()
    except Exception:
        pass

    try:
        data = _fetch_mp3_bytes(item)
        if data:
            real_mb = f"{len(data) / (1024 * 1024):.1f} MB"
            cap = build_audio_caption(dur_str, real_mb)
            bio = io.BytesIO(data)
            bio.name = safe_filename(item["performer"], raw_title)

            sent = bot.send_audio(
                chat_id,
                bio,
                title=raw_title,
                performer=perf,
                duration=item["dur_sec"] or None,
                caption=cap,
                parse_mode="HTML",
                timeout=30
            )
            if sent and sent.audio:
                real_dur = sent.audio.duration or item["dur_sec"]
                save_cached(ck, sent.audio.file_id, raw_title, item["performer"], real_dur, real_mb)

            stop_anim.set()
            if status_msg:
                try:
                    bot.delete_message(chat_id, status_msg.message_id)
                except Exception:
                    pass
            print(f"⚡ FULL MP3 ({time.time() - t0:.2f}s): {bio.name} ({real_mb})")
            return
    except Exception as e:
        print(f"❌ MP3 xato: {e}")

    stop_anim.set()
    if status_msg:
        try:
            bot.edit_message_text("❌ <b>Qo'shiqni yuklab bo'lmadi.</b>", chat_id, status_msg.message_id, parse_mode="HTML")
        except Exception:
            pass
    else:
        bot.send_message(chat_id, "❌ <b>Qo'shiqni yuklab bo'lmadi.</b>", parse_mode="HTML")

# ==========================================
# 5. HANDLERLAR (MINUT + MB RO'YXATDA)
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
        f"⚡ <b>@{u}</b> — Ultra tezkor MP3 bot!\n\nQo'shiq nomi yoki ijrochini yozing:",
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

    lines = []
    for i, x in enumerate(chunk):
        meta = []
        if x.get("dur_str"):
            meta.append(x["dur_str"])
        if x.get("size_mb"):
            meta.append(x["size_mb"])
        badge = f"  <code>[{' • '.join(meta)}]</code>" if meta else ""
        lines.append(f"<b>{start + i + 1}. {html.escape(x['title'])}</b>{badge}")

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
    items = search_ultra_fast("uzbek hit 2026")
    if items:
        SESSIONS[m.from_user.id] = {"q": "🔥 TOP Qo'shiqlar", "items": items}
        txt, mk = build_ui(m.from_user.id, 0)
        bot.send_message(m.chat.id, txt, reply_markup=mk, parse_mode="HTML")
        prefetch_top(items)

@bot.callback_query_handler(func=lambda c: c.data == "top")
def top_cb(c: types.CallbackQuery):
    bot.answer_callback_query(c.id)
    items = search_ultra_fast("uzbek hit 2026")
    if items:
        SESSIONS[c.from_user.id] = {"q": "🔥 TOP Qo'shiqlar", "items": items}
        txt, mk = build_ui(c.from_user.id, 0)
        bot.send_message(c.message.chat.id, txt, reply_markup=mk, parse_mode="HTML")
        prefetch_top(items)

@bot.message_handler(func=lambda m: m.text and not m.text.startswith("/"))
def text_search(m: types.Message):
    q = m.text.strip()
    items = search_ultra_fast(q)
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
    bot.answer_callback_query(c.id, "⚡ Yuklanmoqda...")
    send_full_mp3_animated(c.message.chat.id, sess["items"][idx])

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
