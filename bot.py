
import os
import re
import io
import csv
import html
import json
import time
import random
import asyncio
import secrets
import threading
from collections import OrderedDict
from urllib.parse import quote, quote_plus
from http.server import HTTPServer, BaseHTTPRequestHandler
from concurrent.futures import ThreadPoolExecutor, as_completed

import httpx
from bs4 import BeautifulSoup
import telebot
from telebot import types, apihelper
import yt_dlp
import imageio_ffmpeg
from shazamio import Shazam
import psycopg2
from psycopg2 import pool

# ==========================================
# 1. ASOSIY SOZLAMALAR VA KONFIGURATSIYA
# ==========================================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
SUPER_ADMIN_ID = int(os.environ.get("SUPER_ADMIN_ID", "0").strip() or 0)
PORT = int(os.environ.get("PORT", "10000"))
PROXY_URL = os.environ.get("PROXY_URL", "").strip() or None

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN muhit o'zgaruvchisi kiritilmagan!")

apihelper.CONNECT_TIMEOUT = 15
apihelper.READ_TIMEOUT = 90
apihelper.WRITE_TIMEOUT = 90

os.makedirs("downloads", exist_ok=True)
FFMPEG_BIN = imageio_ffmpeg.get_ffmpeg_exe()

bot = telebot.TeleBot(BOT_TOKEN, threaded=True, num_threads=80)

UZ_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "uz-UZ,uz;q=0.9,ru-RU;q=0.8,en-US;q=0.7"
}

HTTP = httpx.Client(
    http2=False,
    proxy=PROXY_URL,
    timeout=httpx.Timeout(12.0, connect=4.0),
    limits=httpx.Limits(max_connections=150, max_keepalive_connections=80, keepalive_expiry=60.0),
    follow_redirects=True,
    headers=UZ_HEADERS
)

FAST_POOL = ThreadPoolExecutor(max_workers=60)
DL_POOL = ThreadPoolExecutor(max_workers=25)
DOWNLOAD_SEMAPHORE = threading.Semaphore(30)

MAX_MEDIA_CACHE = 100_000
MAX_SESSION_CACHE = 30_000
QUERY_CACHE_TTL = 1800
TOP_CACHE_TTL = 3600

MEM_LOCK = threading.RLock()
MEM = {
    "users": {},
    "channels": OrderedDict(),
    "ads": {},
    "admins": {},
    "settings": {"show_bot_tag": "1"},
    "favorites": {},
    "media_cache": OrderedDict(),
    "title_cache": OrderedDict(),
    "sub_ttl": {},
    "sub_logs": [],
    "join_requests": set(),
    "popup_cd": {},
    "total_reqs": 0
}

SYNC_QUEUE = {
    "users": {},
    "media_cache": {},
    "ad_views": {},
    "ad_clicks": {},
    "ch_shown": {},
    "ch_joined": {},
    "sub_logs": []
}

SEARCH_CACHE = OrderedDict()
QUERY_RESULT_CACHE = OrderedDict()
INLINE_RESULTS_CACHE = OrderedDict()
TOP_COUNTRY_CACHE = {}
TOP_FETCH_LOCKS = {}
ADMIN_STATE = {}
BROADCAST_STOP = False
BOT_USERNAME_CACHE = None

def _lru_set(od: OrderedDict, key, value, max_size: int):
    if key in od:
        od.move_to_end(key)
    od[key] = value
    while len(od) > max_size:
        od.popitem(last=False)

def esc(text) -> str:
    return html.escape(str(text or ""))

def get_bot_username() -> str:
    global BOT_USERNAME_CACHE
    if not BOT_USERNAME_CACHE:
        try:
            BOT_USERNAME_CACHE = bot.get_me().username or "music_bot"
        except Exception:
            BOT_USERNAME_CACHE = "music_bot"
    return BOT_USERNAME_CACHE

def normalize_tg_url(raw: str) -> str:
    s = (raw or "").strip()
    if not s or s == "-":
        return ""
    if s.startswith("@"):
        return f"https://t.me/{s[1:]}"
    if s.startswith("t.me/"):
        return f"https://{s}"
    return s

def normalize_title_key(title: str) -> str:
    s = re.sub(r"\[[^\]]*\]|\([^\)]*\)", "", (title or "").lower())
    s = re.sub(r"[^a-z0-9а-яёўқғҳ\s]", " ", s)
    return " ".join(s.split())[:80]

def format_duration(sec: int) -> str:
    if not sec or sec <= 0:
        return ""
    m, s = divmod(int(sec), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"

def parse_dur_to_sec(raw: str) -> int:
    if not raw:
        return 0
    parts = [int(p) for p in re.findall(r"\d+", raw)]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    return 0

def safe_mp3_filename(artist: str, title: str) -> str:
    base = f"{artist} - {title}" if artist else title
    clean = re.sub(r'[\\/*?:"<>|]+', "", base).strip() or "audio"
    return f"{clean[:95]}.mp3"

def generate_stat_token(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"

def parse_url_buttons_text(raw: str):
    if not raw or raw.strip() == "-":
        return None
    markup = types.InlineKeyboardMarkup(row_width=1)
    added = 0
    for line in raw.strip().splitlines():
        if " - " in line:
            label, url = line.rsplit(" - ", 1)
            safe_u = normalize_tg_url(url)
            if label.strip() and safe_u.startswith(("http://", "https://")):
                markup.add(types.InlineKeyboardButton(text=label.strip()[:45], url=safe_u))
                added += 1
    return markup if added > 0 else None

# ==========================================
# 2. KO'P TILLI MATNLAR (UZ / RU / EN) & TOP DAVLATLAR
# ==========================================
TOP_COUNTRIES = [
    {"code": "uz", "flag": "🇺🇿", "name_uz": "O'zbekiston TOP", "name_ru": "ТОП Узбекистан", "name_en": "Uzbekistan TOP", "queries": ["uzbek hit 2026", "jaloliddin ahmadaliyev", "hamdam sobirov", "ozoda nursaidova", "mister qaxa"]},
    {"code": "world", "flag": "🌍", "name_uz": "Jahon TOP", "name_ru": "Мировой ТОП", "name_en": "Global TOP", "queries": ["global top hits 2026", "the weeknd", "billie eilish", "bruno mars", "taylor swift"]},
    {"code": "ru", "flag": "🇷🇺", "name_uz": "Rossiya TOP", "name_ru": "ТОП Россия", "name_en": "Russia TOP", "queries": ["русские хиты 2026", "miyagi", "anna asti", "macan", "jony"]},
    {"code": "tr", "flag": "🇹🇷", "name_uz": "Turkiya TOP", "name_ru": "ТОП Турция", "name_en": "Turkey TOP", "queries": ["turkce hit sarkilar 2026", "semicenk", "tarkan", "mabel matiz", "mustafa ceceli"]},
    {"code": "kz", "flag": "🇰🇿", "name_uz": "Qozog'iston TOP", "name_ru": "ТОП Казахстан", "name_en": "Kazakhstan TOP", "queries": ["қазақша хит әндер 2026", "jah khalib", "skriptonit", "irina kairatovna", "kairat nurtas"]},
    {"code": "us", "flag": "🇺🇸", "name_uz": "AQSH Billboard", "name_ru": "ТОП США", "name_en": "USA Billboard", "queries": ["billboard hot 100", "kendrick lamar", "sabrina carpenter", "post malone", "eminem"]}
]

LANG_TEXTS = {
    "uz": {
        "choose_lang": "🌐 <b>Tilni tanlang / Выберите язык / Choose language:</b>",
        "lang_saved": "✅ <b>Til saqlandi: O'zbekcha</b>",
        "start_msg": (
            "🔥 <b>Assalomu alaykum! @{bot_user} ga xush kelibsiz!</b>\n\n"
            "🎬 <b>Video, rasm va media yuklash:</b>\n"
            "YouTube, Shorts, Instagram, TikTok, Facebook, Pinterest, Snapchat, Likee, Telegram va Threads havolalarini yuboring — tez yuklab beraman.\n"
            "<i>Videodan MP3 ajratish tugmasi ham bor!</i>\n\n"
            "🎵 <b>Qo'shiq qidirish (Nomi, Ijrochi yoki Matnidan):</b>\n"
            "Qo'shiq nomi, ijrochi yoki qo'shiq matnidan so'zlar yozing — har doim 10 tadan 30 tagacha aniq MP3 topib beraman.\n\n"
            "🎙 <b>Shazam — musiqani aniqlash:</b>\n"
            "Ovoz, audio, video yoki dumaloq video yuboring — musiqani aniqlab, darhol MP3 qilib beraman.\n\n"
            "⚡ <b>Inline rejim:</b> Istalgan chatda <code>@{bot_user} qo'shiq nomi</code> yozib darhol musiqa yuboring!\n"
            "🔥 /top — Dunyo va 5 davlat TOP qo'shiqlari\n"
            "❤️ /fav — Sevimli musiqalar | 🌐 /lang — Til\n\n"
            "👇 <b>Havola, qo'shiq nomi, matni yoki ovoz yuboring!</b>"
        ),
        "inline_try_btn": "🔎 Istalgan chatda qidirish",
        "add_group": "GURUHGA QO'SHISH ➕",
        "sub_req": "🔒 <b>Botdan to'liq foydalanish uchun quyidagi kanallarga a'zo bo'ling:</b>",
        "sub_check": "✅ Tekshirish",
        "sub_not_yet": "❌ Hali barcha kanallarga a'zo bo'lmadingiz!",
        "sub_ok": "✅ <b>Rahmat! Obuna tasdiqlandi. Endi qo'shiq nomi yoki havola yuboring!</b>",
        "loading": "⏳ Yuklanmoqda...",
        "dl_mp3_btn": "🎵 MP3 yuklab olish",
        "fav_add": "❤️ Saqlash",
        "fav_added": "❤️ Sevimlilarga saqlandi!",
        "fav_removed": "💔 Sevimlilardan olib tashlandi.",
        "share_inline_btn": "📤 Do'stlarga ulashish",
        "dl_audio_err": "❌ <b>Musiqani yuklab bo'lmadi.</b> Boshqa variantni tanlang.",
        "dl_video_err": "❌ <b>Havolani yuklab bo'lmadi.</b> Profil yopiq yoki havola noto'g'ri.",
        "shazam_prompt": "🎙 <b>Musiqani aniqlash (Shazam):</b>\nOvozli xabar, audio, video yoki dumaloq video yuboring!",
        "shazam_wait": "🎙 <b>Musiqa aniqlanmoqda...</b>",
        "shazam_found": "🎵 <b>Topildi:</b> {artist} — {title}\n⏳ <i>MP3 yuklanmoqda...</i>",
        "shazam_not_found": "❌ <b>Musiqa aniqlanmadi.</b> Tiniqroq ovoz yuboring.",
        "search_not_found": "❌ <b>Hech narsa topilmadi.</b> Boshqa nom bilan urinib ko'ring.",
        "search_err": "⚠️ <b>Qidiruvda xatolik yuz berdi.</b> Qayta urinib ko'ring.",
        "top_header": "{flag} {country}",
        "fav_title": "❤️ Sevimli musiqalarim",
        "fav_empty": "💔 <b>Sevimli musiqalar ro'yxati bo'sh.</b>\nQo'shiq yuklaganingizda ostidagi <b>❤️ Saqlash</b> tugmasini bosing.",
        "expired": "⚠️ Ro'yxat eskirgan. Qaytadan qidiring.",
        "refresh": "🔄 Yangilash",
        "excel_btn": "📥 Excel (CSV) yuklash"
    },
    "ru": {
        "choose_lang": "🌐 <b>Выберите язык:</b>",
        "lang_saved": "✅ <b>Язык сохранён: Русский</b>",
        "start_msg": (
            "🔥 <b>Привет! Добро пожаловать в @{bot_user}!</b>\n\n"
            "🎬 <b>Скачивание видео и фото:</b>\n"
            "Отправьте ссылку из YouTube, Shorts, Instagram, TikTok, Facebook, Pinterest, Snapchat, Likee, Telegram или Threads.\n\n"
            "🎵 <b>Поиск музыки (по названию или тексту):</b>\n"
            "Напишите название, исполнителя или слова из песни — найду от 10 до 30 треков.\n\n"
            "🎙 <b>Shazam — распознавание музыки:</b>\n"
            "Отправьте голосовое, аудио или видео — сразу пришлю MP3.\n\n"
            "⚡ <b>Inline режим:</b> Введите <code>@{bot_user} название</code> в любом чате!\n"
            "🔥 /top — Мировой ТОП и 5 стран | ❤️ /fav — Избранное | 🌐 /lang — Язык"
        ),
        "inline_try_btn": "🔎 Искать в любом чате",
        "add_group": "ДОБАВИТЬ В ГРУППУ ➕",
        "sub_req": "🔒 <b>Подпишитесь на каналы ниже для использования бота:</b>",
        "sub_check": "✅ Проверить",
        "sub_not_yet": "❌ Вы подписались не на все каналы!",
        "sub_ok": "✅ <b>Спасибо! Подписка подтверждена. Отправьте запрос!</b>",
        "loading": "⏳ Загрузка...",
        "dl_mp3_btn": "🎵 Скачать MP3",
        "fav_add": "❤️ В избранное",
        "fav_added": "❤️ Добавлено в избранное!",
        "fav_removed": "💔 Удалено из избранного.",
        "share_inline_btn": "📤 Поделиться",
        "dl_audio_err": "❌ <b>Не удалось скачать трек.</b> Выберите другой.",
        "dl_video_err": "❌ <b>Не удалось скачать по ссылке.</b>",
        "shazam_prompt": "🎙 <b>Shazam:</b> Отправьте голосовое, аудио или видео!",
        "shazam_wait": "🎙 <b>Распознаю музыку...</b>",
        "shazam_found": "🎵 <b>Найдено:</b> {artist} — {title}\n⏳ <i>Скачиваю MP3...</i>",
        "shazam_not_found": "❌ <b>Трек не распознан.</b>",
        "search_not_found": "❌ <b>Ничего не найдено.</b>",
        "search_err": "⚠️ <b>Ошибка поиска.</b>",
        "top_header": "{flag} {country}",
        "fav_title": "❤️ Избранные треки",
        "fav_empty": "💔 <b>Список избранного пуст.</b>",
        "expired": "⚠️ Список устарел. Поищите снова.",
        "refresh": "🔄 Обновить",
        "excel_btn": "📥 Скачать Excel (CSV)"
    },
    "en": {
        "choose_lang": "🌐 <b>Choose your language:</b>",
        "lang_saved": "✅ <b>Language saved: English</b>",
        "start_msg": (
            "🔥 <b>Welcome to @{bot_user}!</b>\n\n"
            "🎬 <b>Download Videos & Media:</b>\n"
            "Send links from YouTube, Shorts, Instagram, TikTok, Facebook, Pinterest, Snapchat, Likee, Telegram, or Threads.\n\n"
            "🎵 <b>Music Search (by Title or Lyrics):</b>\n"
            "Send a song title, artist, or lyrics to get 10 to 30 MP3 results.\n\n"
            "🎙 <b>Shazam Recognition:</b>\n"
            "Send a voice note, audio, or video to identify and download the MP3.\n\n"
            "⚡ <b>Inline Mode:</b> Type <code>@{bot_user} song name</code> in any chat!\n"
            "🔥 /top — World TOP & 5 countries | ❤️ /fav — Favorites | 🌐 /lang — Language"
        ),
        "inline_try_btn": "🔎 Search in any chat",
        "add_group": "ADD TO GROUP ➕",
        "sub_req": "🔒 <b>Please join the channels below to continue:</b>",
        "sub_check": "✅ Verify",
        "sub_not_yet": "❌ You haven't joined all channels yet!",
        "sub_ok": "✅ <b>Verified! Send a song name or link now.</b>",
        "loading": "⏳ Downloading...",
        "dl_mp3_btn": "🎵 Download MP3",
        "fav_add": "❤️ Save",
        "fav_added": "❤️ Saved to favorites!",
        "fav_removed": "💔 Removed from favorites.",
        "share_inline_btn": "📤 Share",
        "dl_audio_err": "❌ <b>Failed to download track.</b> Try another result.",
        "dl_video_err": "❌ <b>Failed to download link.</b>",
        "shazam_prompt": "🎙 <b>Shazam:</b> Send a voice note, audio, or video!",
        "shazam_wait": "🎙 <b>Recognizing song...</b>",
        "shazam_found": "🎵 <b>Found:</b> {artist} — {title}\n⏳ <i>Downloading MP3...</i>",
        "shazam_not_found": "❌ <b>Song not recognized.</b>",
        "search_not_found": "❌ <b>Nothing found.</b>",
        "search_err": "⚠️ <b>Search error.</b>",
        "top_header": "{flag} {country}",
        "fav_title": "❤️ My Favorite Songs",
        "fav_empty": "💔 <b>Your favorites list is empty.</b>",
        "expired": "⚠️ List expired. Please search again.",
        "refresh": "🔄 Refresh",
        "excel_btn": "📥 Download Excel (CSV)"
    }
}

def get_user_lang(user_id: int) -> str:
    with MEM_LOCK:
        u = MEM["users"].get(user_id)
        return (u.get("lang") if u else "") or "uz"

def t(user_id: int, key: str, **kwargs) -> str:
    lang = get_user_lang(user_id)
    pack = LANG_TEXTS.get(lang, LANG_TEXTS["uz"])
    txt = pack.get(key, LANG_TEXTS["uz"].get(key, key))
    return txt.format(**kwargs) if kwargs else txt

def lang_keyboard():
    kb = types.InlineKeyboardMarkup(row_width=3)
    kb.add(
        types.InlineKeyboardButton("🇺🇿 O'zbekcha", callback_data="set_lang:uz"),
        types.InlineKeyboardButton("🇷🇺 Русский", callback_data="set_lang:ru"),
        types.InlineKeyboardButton("🇬🇧 English", callback_data="set_lang:en")
    )
    return kb

# ==========================================
# 3. SUPABASE POSTGRESQL POOL + 0.000s RAM SINXRONIZATSIYA
# ==========================================
DB_POOL = None

def init_db_pool():
    global DB_POOL
    if not DATABASE_URL:
        return None
    try:
        url = DATABASE_URL
        if "sslmode=" not in url:
            url += ("&" if "?" in url else "?") + "sslmode=require"
        DB_POOL = psycopg2.pool.ThreadedConnectionPool(1, 12, dsn=url, connect_timeout=10)
        return DB_POOL
    except Exception as e:
        print(f"DB Pool ulanish xatosi: {e}")
        return None

def get_pg_conn():
    if DB_POOL:
        try:
            return DB_POOL.getconn()
        except Exception:
            pass
    if DATABASE_URL:
        return psycopg2.connect(DATABASE_URL, connect_timeout=10)
    return None

def put_pg_conn(conn):
    if not conn:
        return
    if DB_POOL:
        try:
            DB_POOL.putconn(conn)
            return
        except Exception:
            pass
    try:
        conn.close()
    except Exception:
        pass

def exec_immediate_pg(sql: str, params=()):
    def _bg():
        conn = get_pg_conn()
        if not conn:
            return
        try:
            with conn.cursor() as cur:
                cur.execute(sql, params)
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
        finally:
            put_pg_conn(conn)
    threading.Thread(target=_bg, daemon=True).start()

def init_and_load_supabase():
    init_db_pool()
    conn = get_pg_conn()
    if not conn:
        print("⚠️ DATABASE_URL berilmagan — faqat RAM rejimida ishlayapti.")
        if SUPER_ADMIN_ID:
            MEM["admins"][SUPER_ADMIN_ID] = "Super Admin"
        return

    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    user_id BIGINT PRIMARY KEY,
                    chat_type TEXT DEFAULT 'private',
                    username TEXT DEFAULT '',
                    lang TEXT DEFAULT 'uz',
                    is_banned INT DEFAULT 0,
                    is_left INT DEFAULT 0,
                    joined_ts DOUBLE PRECISION DEFAULT 0,
                    last_active DOUBLE PRECISION DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS channels (
                    channel_id TEXT PRIMARY KEY,
                    title TEXT,
                    channel_type TEXT DEFAULT 'public',
                    invite_link TEXT,
                    target_limit INT DEFAULT 0,
                    current_count INT DEFAULT 0,
                    shown_count INT DEFAULT 0,
                    stat_token TEXT
                );
                CREATE TABLE IF NOT EXISTS ads (
                    id INT PRIMARY KEY,
                    ad_type TEXT,
                    text TEXT,
                    url TEXT,
                    media_type TEXT DEFAULT 'text',
                    media_file_id TEXT DEFAULT '',
                    max_views INT DEFAULT 0,
                    current_views INT DEFAULT 0,
                    clicks INT DEFAULT 0,
                    expires_at DOUBLE PRECISION DEFAULT 0,
                    is_fallback INT DEFAULT 0,
                    is_active INT DEFAULT 1,
                    stat_token TEXT
                );
                CREATE TABLE IF NOT EXISTS admins (
                    user_id BIGINT PRIMARY KEY,
                    name TEXT
                );
                CREATE TABLE IF NOT EXISTS settings (
                    k TEXT PRIMARY KEY,
                    v TEXT
                );
                CREATE TABLE IF NOT EXISTS favorites (
                    user_id BIGINT,
                    url TEXT,
                    title TEXT,
                    created_ts DOUBLE PRECISION,
                    PRIMARY KEY (user_id, url)
                );
                CREATE TABLE IF NOT EXISTS media_cache (
                    cache_id TEXT PRIMARY KEY,
                    file_id TEXT,
                    media_type TEXT,
                    title TEXT
                );
                CREATE TABLE IF NOT EXISTS sub_logs (
                    id SERIAL PRIMARY KEY,
                    channel_id TEXT,
                    user_id BIGINT,
                    first_name TEXT,
                    username TEXT,
                    subscribed_at TEXT
                );
            """)
            if SUPER_ADMIN_ID:
                cur.execute("INSERT INTO admins (user_id, name) VALUES (%s, %s) ON CONFLICT DO NOTHING", (SUPER_ADMIN_ID, "Super Admin"))
            conn.commit()

            with MEM_LOCK:
                cur.execute("SELECT user_id, chat_type, username, lang, is_banned, is_left, joined_ts, last_active FROM users")
                for r in cur.fetchall():
                    MEM["users"][r[0]] = {
                        "chat_type": r[1] or "private",
                        "username": (r[2] or "").lower(),
                        "lang": r[3] or "uz",
                        "is_banned": r[4] or 0,
                        "is_left": r[5] or 0,
                        "joined_ts": r[6] or 0.0,
                        "last_active": r[7] or 0.0
                    }

                cur.execute("SELECT channel_id, title, channel_type, invite_link, target_limit, current_count, shown_count, stat_token FROM channels")
                for r in cur.fetchall():
                    MEM["channels"][r[0]] = {
                        "channel_id": r[0], "title": r[1], "channel_type": r[2],
                        "invite_link": r[3], "target_limit": r[4] or 0,
                        "current_count": r[5] or 0, "shown_count": r[6] or 0,
                        "stat_token": r[7] or generate_stat_token("ch")
                    }

                cur.execute("SELECT id, ad_type, text, url, media_type, media_file_id, max_views, current_views, clicks, expires_at, is_fallback, is_active, stat_token FROM ads")
                for r in cur.fetchall():
                    MEM["ads"][r[0]] = {
                        "id": r[0], "ad_type": r[1], "text": r[2], "url": r[3] or "",
                        "media_type": r[4] or "text", "media_file_id": r[5] or "",
                        "max_views": r[6] or 0, "current_views": r[7] or 0,
                        "clicks": r[8] or 0, "expires_at": r[9] or 0.0,
                        "is_fallback": r[10] or 0, "is_active": r[11] if r[11] is not None else 1,
                        "stat_token": r[12] or generate_stat_token("ad")
                    }

                cur.execute("SELECT user_id, name FROM admins")
                for r in cur.fetchall():
                    MEM["admins"][r[0]] = r[1] or "Admin"

                cur.execute("SELECT k, v FROM settings")
                for r in cur.fetchall():
                    MEM["settings"][r[0]] = r[1]

                cur.execute("SELECT user_id, url, title, created_ts FROM favorites ORDER BY created_ts DESC")
                for r in cur.fetchall():
                    MEM["favorites"].setdefault(r[0], []).append({"url": r[1], "title": r[2], "created_ts": r[3] or 0})

                cur.execute(f"SELECT cache_id, file_id, media_type, title FROM media_cache LIMIT {MAX_MEDIA_CACHE}")
                for r in cur.fetchall():
                    _lru_set(MEM["media_cache"], r[0], (r[1], r[2], r[3]), MAX_MEDIA_CACHE)
                    nk = normalize_title_key(r[3])
                    if nk:
                        _lru_set(MEM["title_cache"], nk, (r[1], r[2], r[3]), MAX_MEDIA_CACHE)

                cur.execute("SELECT channel_id, user_id, first_name, username, subscribed_at FROM sub_logs ORDER BY id DESC LIMIT 1000")
                MEM["sub_logs"] = list(reversed([
                    {"channel_id": r[0], "user_id": r[1], "first_name": r[2], "username": r[3], "subscribed_at": r[4]}
                    for r in cur.fetchall()
                ]))
        print(f"✅ Supabase RAM'ga yuklandi: {len(MEM['users'])} user, {len(MEM['media_cache'])} kesh.")
    except Exception as e:
        print(f"Supabase yuklash xatosi: {e}")
    finally:
        put_pg_conn(conn)

def flush_sync_queue_to_supabase():
    with MEM_LOCK:
        users_batch = list(SYNC_QUEUE["users"].values())
        SYNC_QUEUE["users"].clear()
        cache_batch = list(SYNC_QUEUE["media_cache"].items())
        SYNC_QUEUE["media_cache"].clear()
        ad_views = dict(SYNC_QUEUE["ad_views"])
        SYNC_QUEUE["ad_views"].clear()
        ad_clicks = dict(SYNC_QUEUE["ad_clicks"])
        SYNC_QUEUE["ad_clicks"].clear()
        ch_shown = dict(SYNC_QUEUE["ch_shown"])
        SYNC_QUEUE["ch_shown"].clear()
        ch_joined = dict(SYNC_QUEUE["ch_joined"])
        SYNC_QUEUE["ch_joined"].clear()
        logs_batch = list(SYNC_QUEUE["sub_logs"])
        SYNC_QUEUE["sub_logs"].clear()

    if not any([users_batch, cache_batch, ad_views, ad_clicks, ch_shown, ch_joined, logs_batch]):
        return

    conn = get_pg_conn()
    if not conn:
        return
    try:
        with conn.cursor() as cur:
            for u in users_batch:
                cur.execute("""
                    INSERT INTO users (user_id, chat_type, username, lang, is_banned, is_left, joined_ts, last_active)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (user_id) DO UPDATE SET
                        chat_type = EXCLUDED.chat_type,
                        username = CASE WHEN EXCLUDED.username <> '' THEN EXCLUDED.username ELSE users.username END,
                        lang = CASE WHEN EXCLUDED.lang <> '' THEN EXCLUDED.lang ELSE users.lang END,
                        is_banned = EXCLUDED.is_banned,
                        is_left = EXCLUDED.is_left,
                        last_active = EXCLUDED.last_active
                """, u)
            for cid, (fid, mtype, title) in cache_batch:
                cur.execute("""
                    INSERT INTO media_cache (cache_id, file_id, media_type, title)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (cache_id) DO UPDATE SET file_id = EXCLUDED.file_id
                """, (cid, fid, mtype, title))
            for aid, inc in ad_views.items():
                cur.execute("UPDATE ads SET current_views = current_views + %s WHERE id = %s", (inc, aid))
            for aid, inc in ad_clicks.items():
                cur.execute("UPDATE ads SET clicks = clicks + %s WHERE id = %s", (inc, aid))
            for ch_id, inc in ch_shown.items():
                cur.execute("UPDATE channels SET shown_count = shown_count + %s WHERE channel_id = %s", (inc, ch_id))
            for ch_id, inc in ch_joined.items():
                cur.execute("UPDATE channels SET current_count = current_count + %s WHERE channel_id = %s", (inc, ch_id))
            for lg in logs_batch:
                cur.execute(
                    "INSERT INTO sub_logs (channel_id, user_id, first_name, username, subscribed_at) VALUES (%s, %s, %s, %s, %s)",
                    (lg["channel_id"], lg["user_id"], lg["first_name"], lg["username"], lg["subscribed_at"])
                )
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
    finally:
        put_pg_conn(conn)

def background_supabase_sync_worker():
    while True:
        time.sleep(8)
        flush_sync_queue_to_supabase()

def cleanup_old_downloads_worker():
    while True:
        time.sleep(600)
        now = time.time()
        try:
            for fn in os.listdir("downloads"):
                fp = os.path.join("downloads", fn)
                if os.path.isfile(fp) and (now - os.path.getmtime(fp) > 900):
                    os.remove(fp)
        except Exception:
            pass

# ==========================================
# 4. TURBO MUSIQA QIDIRUV (DOIMIY 10-30 NATIJA + MATNDAN QIDIRUV + YOUTUBE/MP3)
# ==========================================
DIRECT_MP3_RAM = OrderedDict()

UZ_CYR_MAP = {
    "sh": "ш", "ch": "ч", "yo": "ё", "yu": "ю", "ya": "я", "ye": "е",
    "o'": "ў", "o‘": "ў", "g'": "ғ", "g‘": "ғ",
    "a": "а", "b": "б", "d": "д", "e": "е", "f": "ф", "g": "г", "h": "ҳ",
    "i": "и", "j": "ж", "k": "к", "l": "л", "m": "м", "n": "н", "o": "о",
    "p": "п", "q": "қ", "r": "р", "s": "с", "t": "т", "u": "у", "v": "в",
    "x": "х", "y": "й", "z": "з"
}

def _latin_to_cyrillic_uz(text: str) -> str:
    s = text.lower()
    for k in ("sh", "ch", "yo", "yu", "ya", "ye", "o'", "o‘", "g'", "g‘"):
        s = s.replace(k, UZ_CYR_MAP[k])
    return "".join(UZ_CYR_MAP.get(ch, ch) for ch in s)

def _resolve_lyrics_to_song_titles(query: str):
    words = query.split()
    if len(words) < 3:
        return []
    found_titles = []
    try:
        r = HTTP.get("https://lrclib.net/api/search", params={"q": query}, timeout=2.0)
        if r.status_code == 200:
            for item in (r.json() or [])[:3]:
                t_name = (item.get("trackName") or "").strip()
                a_name = (item.get("artistName") or "").strip()
                if t_name:
                    full = f"{a_name} - {t_name}" if a_name else t_name
                    if full not in found_titles:
                        found_titles.append(full)
    except Exception:
        pass
    if not found_titles:
        try:
            r2 = HTTP.get("https://genius.com/api/search/multi", params={"q": query}, timeout=2.0)
            if r2.status_code == 200:
                sections = ((r2.json().get("response") or {}).get("sections") or [])
                for sec in sections:
                    if sec.get("type") in ("song", "lyric"):
                        for hit in (sec.get("hits") or [])[:2]:
                            res = hit.get("result") or {}
                            t_name = (res.get("title") or "").strip()
                            a_name = ((res.get("primary_artist") or {}).get("name") or "").strip()
                            if t_name:
                                full = f"{a_name} - {t_name}" if a_name else t_name
                                if full not in found_titles:
                                    found_titles.append(full)
        except Exception:
            pass
    return found_titles[:2]

def _build_query_variants(query: str):
    q = " ".join(query.strip().split())
    ql = q.lower()
    variants = [q]

    has_cyrillic = bool(re.search(r"[а-яёўқғҳ]", ql))
    if not has_cyrillic:
        fixed_double = re.sub(r"\bmuhamad", "muhammad", ql)
        if fixed_double != ql and fixed_double not in [v.lower() for v in variants]:
            variants.append(fixed_double)
        cyr_v = _latin_to_cyrillic_uz(fixed_double)
        if cyr_v != fixed_double and cyr_v not in [v.lower() for v in variants]:
            variants.append(cyr_v)

    if len(q.split()) >= 3:
        for lt in _resolve_lyrics_to_song_titles(q):
            if lt.lower() not in [v.lower() for v in variants]:
                variants.append(lt)

    return variants[:3]

def _score_relevance(item_title: str, query_variants: list) -> int:
    tl = normalize_title_key(item_title)
    if not tl:
        return 0
    best = 0
    for idx, qv in enumerate(query_variants):
        qk = normalize_title_key(qv)
        if not qk:
            continue
        words = [w for w in qk.split() if len(w) >= 2]
        if not words:
            continue
        matched = sum(1 for w in words if w in tl)
        score = int((matched / len(words)) * 100)
        if qk in tl:
            score += 40
        if idx == 0:
            score += 10
        if score > best:
            best = score
    return best

def _src_hitmotop_host(host: str, query: str, limit: int = 25):
    try:
        r = HTTP.get(f"{host}/search?q={quote_plus(query)}", timeout=3.0)
        if r.status_code != 200:
            return []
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
            out.append({
                "id": mp3,
                "title": full,
                "raw_title": title or full,
                "performer": artist,
                "url": mp3,
                "duration": format_duration(dur_sec) or dur_raw,
                "dur_sec": dur_sec,
                "referer": f"{host}/",
                "source": "direct"
            })
        return out
    except Exception:
        return []

def _src_mp3party(query: str, limit: int = 18):
    try:
        r = HTTP.get(f"https://mp3party.net/search?q={quote_plus(query)}", timeout=3.0)
        if r.status_code != 200:
            return []
        soup = BeautifulSoup(r.text, "html.parser")
        out = []
        for el in soup.select(".track-item")[:limit]:
            mp3 = el.get("data-js-url") or ""
            if not mp3.startswith("http"):
                continue
            artist_el = el.select_one(".track-item__artist")
            title_el = el.select_one(".track-item__name")
            artist = artist_el.get_text(strip=True) if artist_el else ""
            title = title_el.get_text(strip=True) if title_el else ""
            if not title:
                continue
            full = f"{artist} - {title}" if artist else title
            dur_el = el.select_one(".track-item__time")
            dur_raw = dur_el.get_text(strip=True) if dur_el else ""
            dur_sec = parse_dur_to_sec(dur_raw)
            out.append({
                "id": mp3,
                "title": full,
                "raw_title": title,
                "performer": artist,
                "url": mp3,
                "duration": format_duration(dur_sec) or dur_raw,
                "dur_sec": dur_sec,
                "referer": "https://mp3party.net/",
                "source": "direct"
            })
        return out
    except Exception:
        return []

def _src_sefon(query: str, limit: int = 18):
    try:
        r = HTTP.get(f"https://sefon.pro/search/{quote(query)}/", timeout=3.0)
        if r.status_code != 200:
            return []
        soup = BeautifulSoup(r.text, "html.parser")
        out = []
        for el in soup.select(".mp3")[:limit]:
            mp3 = el.get("data-mp3") or ""
            if not mp3.startswith("http"):
                continue
            artist_el = el.select_one(".artist_name")
            title_el = el.select_one(".song_name")
            artist = artist_el.get_text(strip=True) if artist_el else ""
            title = title_el.get_text(strip=True) if title_el else ""
            if not title:
                continue
            full = f"{artist} - {title}" if artist else title
            dur_el = el.select_one(".duration")
            dur_raw = dur_el.get_text(strip=True) if dur_el else ""
            dur_sec = parse_dur_to_sec(dur_raw)
            out.append({
                "id": mp3,
                "title": full,
                "raw_title": title,
                "performer": artist,
                "url": mp3,
                "duration": format_duration(dur_sec) or dur_raw,
                "dur_sec": dur_sec,
                "referer": "https://sefon.pro/",
                "source": "direct"
            })
        return out
    except Exception:
        return []

def _src_audius(query: str, limit: int = 15):
    try:
        r = HTTP.get(
            "https://discoveryprovider.audius.co/v1/tracks/search",
            params={"query": query, "app_name": "TaronaUzBot"},
            timeout=3.0
        )
        if r.status_code != 200:
            return []
        data = r.json().get("data") or []
        out = []
        for tr in data[:limit]:
            tid = tr.get("id")
            title = (tr.get("title") or "").strip()
            artist = ((tr.get("user") or {}).get("name") or "").strip()
            dur_sec = int(tr.get("duration") or 0)
            if not tid or not title:
                continue
            full = f"{artist} - {title}" if artist else title
            mp3_url = f"https://discoveryprovider.audius.co/v1/tracks/{tid}/stream?app_name=TaronaUzBot"
            out.append({
                "id": mp3_url,
                "title": full,
                "raw_title": title,
                "performer": artist,
                "url": mp3_url,
                "duration": format_duration(dur_sec),
                "dur_sec": dur_sec,
                "referer": "https://audius.co/",
                "source": "direct"
            })
        return out
    except Exception:
        return []

def _src_itunes(query: str, country: str = "UZ", limit: int = 15):
    try:
        r = HTTP.get(
            "https://itunes.apple.com/search",
            params={"term": query, "media": "music", "entity": "song", "country": country, "limit": limit},
            timeout=2.5
        )
        if r.status_code != 200:
            return []
        results = r.json().get("results") or []
        out = []
        for item in results:
            title = (item.get("trackName") or "").strip()
            artist = (item.get("artistName") or "").strip()
            dur_ms = int(item.get("trackTimeMillis") or 0)
            dur_sec = dur_ms // 1000
            if not title:
                continue
            full = f"{artist} - {title}" if artist else title
            out.append({
                "id": f"it_{item.get('trackId')}",
                "title": full,
                "raw_title": title,
                "performer": artist,
                "url": f"ytsearch3:{full}",
                "duration": format_duration(dur_sec),
                "dur_sec": dur_sec,
                "referer": "",
                "source": "meta"
            })
        return out
    except Exception:
        return []

def _src_deezer(query: str, limit: int = 15):
    try:
        r = HTTP.get(f"https://api.deezer.com/search?q={quote_plus(query)}&limit={limit}", timeout=2.5)
        if r.status_code != 200:
            return []
        data = r.json().get("data") or []
        out = []
        for d in data:
            title = (d.get("title") or "").strip()
            artist = ((d.get("artist") or {}).get("name") or "").strip()
            dur_sec = int(d.get("duration") or 0)
            if not title:
                continue
            full = f"{artist} - {title}" if artist else title
            out.append({
                "id": f"dz_{d.get('id')}",
                "title": full,
                "raw_title": title,
                "performer": artist,
                "url": f"ytsearch3:{full}",
                "duration": format_duration(dur_sec),
                "dur_sec": dur_sec,
                "referer": "",
                "source": "meta"
            })
        return out
    except Exception:
        return []

def _src_yt_flat(query: str, limit: int = 12):
    """YouTube'dan flat extract_info orqali 1.5s da aniq 12 ta qo'shiq ro'yxatini oladi"""
    try:
        opts = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": "in_playlist",
            "skip_download": True,
            "socket_timeout": 4,
            "geo_bypass": True,
            "extractor_args": {"youtube": {"player_client": ["android_vr", "ios"]}}
        }
        if PROXY_URL:
            opts["proxy"] = PROXY_URL
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
            out = []
            for e in (info.get("entries") or []):
                if not e:
                    continue
                vid_url = e.get("url") or (f"https://www.youtube.com/watch?v={e['id']}" if e.get("id") else "")
                title = (e.get("title") or "").strip()
                dur_sec = int(e.get("duration") or 0)
                if not vid_url or not title or dur_sec > 900:
                    continue
                out.append({
                    "id": vid_url,
                    "title": title,
                    "raw_title": title,
                    "performer": (e.get("uploader") or e.get("channel") or "").strip(),
                    "url": vid_url,
                    "duration": format_duration(dur_sec),
                    "dur_sec": dur_sec,
                    "referer": "",
                    "source": "yt"
                })
            return out
    except Exception:
        return []

def search_music(query: str):
    clean_q = " ".join(query.strip().split())
    q_key = clean_q.lower()
    now = time.time()
    cached_q = QUERY_RESULT_CACHE.get(q_key)
    if cached_q and (now - cached_q["ts"] < QUERY_CACHE_TTL) and len(cached_q["entries"]) >= 10:
        return cached_q["entries"]

    variants = _build_query_variants(clean_q)
    futs = []
    for v in variants:
        futs.append(FAST_POOL.submit(_src_hitmotop_host, "https://uz.hitmotop.com", v, 25))
        futs.append(FAST_POOL.submit(_src_hitmotop_host, "https://rus.hitmotop.com", v, 18))
        futs.append(FAST_POOL.submit(_src_hitmotop_host, "https://eu.hitmotop.com", v, 18))
        futs.append(FAST_POOL.submit(_src_mp3party, v, 18))
        futs.append(FAST_POOL.submit(_src_sefon, v, 18))

    futs.append(FAST_POOL.submit(_src_audius, variants[0], 15))
    futs.append(FAST_POOL.submit(_src_itunes, variants[0], "UZ", 15))
    futs.append(FAST_POOL.submit(_src_deezer, variants[0], 15))
    futs.append(FAST_POOL.submit(_src_yt_flat, variants[0], 12))

    raw_pool = []
    seen = set()

    try:
        for fut in as_completed(futs, timeout=3.2):
            try:
                for item in (fut.result() or []):
                    nk = normalize_title_key(item["title"])
                    if nk and nk not in seen:
                        seen.add(nk)
                        rel = _score_relevance(item["title"], variants)
                        src_bonus = 30 if item.get("source") == "direct" else (10 if item.get("source") == "yt" else 0)
                        raw_pool.append((rel + src_bonus, item))
            except Exception:
                continue
    except Exception:
        pass

    # Har doim kamida 10 ta natija chiqishini kafolatlaymiz
    if len(raw_pool) < 10:
        fallback_q = clean_q.split()[0] if len(clean_q.split()) > 1 and len(clean_q.split()[0]) >= 3 else clean_q
        extra_futs = [
            FAST_POOL.submit(_src_yt_flat, f"{fallback_q} music", 15),
            FAST_POOL.submit(_src_hitmotop_host, "https://uz.hitmotop.com", fallback_q, 15)
        ]
        for ef in extra_futs:
            try:
                for item in (ef.result(timeout=3.0) or []):
                    nk = normalize_title_key(item["title"])
                    if nk and nk not in seen:
                        seen.add(nk)
                        raw_pool.append((5, item))
                    if len(raw_pool) >= 15:
                        break
            except Exception:
                continue

    raw_pool.sort(key=lambda x: x[0], reverse=True)
    final_entries = [x[1] for x in raw_pool[:30]]

    if final_entries:
        _lru_set(QUERY_RESULT_CACHE, q_key, {"ts": now, "entries": final_entries}, 1000)
    return final_entries

def _fetch_direct_mp3_bytes(item: dict):
    url = item.get("url") or ""
    if not url.startswith("http"):
        return None
    if url in DIRECT_MP3_RAM:
        DIRECT_MP3_RAM.move_to_end(url)
        return DIRECT_MP3_RAM[url]
    try:
        headers = {
            "Referer": item.get("referer") or "https://uz.hitmotop.com/",
            "Accept": "audio/mpeg,audio/*;q=0.9,*/*;q=0.8",
            "Range": "bytes=0-"
        }
        r = HTTP.get(url, headers=headers, timeout=9.0)
        ctype = (r.headers.get("content-type") or "").lower()
        if r.status_code in (200, 206) and len(r.content) > 40_000 and "text/html" not in ctype:
            _lru_set(DIRECT_MP3_RAM, url, r.content, 200)
            return r.content
    except Exception:
        pass
    return None

def prefetch_top_results(entries: list):
    def _warm():
        for item in entries[:4]:
            if item.get("source") == "direct":
                _fetch_direct_mp3_bytes(item)
    threading.Thread(target=_warm, daemon=True).start()

# ==========================================
# 5. MEDIA YUKLASH YORDAMCHILARI (YOUTUBE + INSTAGRAM + TIKTOK + MP3)
# ==========================================
COBALT_ENDPOINTS = [
    "https://api.cobalt.tools/",
    "https://cobalt-api.kwiatekmiki.com/",
    "https://cobalt-backend.canine.tools/"
]

def _download_via_cobalt(url: str, mode: str = "video"):
    payload = {
        "url": url,
        "downloadMode": "audio" if mode == "audio" else "auto",
        "audioFormat": "mp3",
        "videoQuality": "720"
    }
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    for ep in COBALT_ENDPOINTS:
        try:
            r = HTTP.post(ep, json=payload, headers=headers, timeout=7.0)
            if r.status_code != 200:
                continue
            data = r.json()
            dl_url = data.get("url")
            if dl_url and dl_url.startswith("http"):
                fr = HTTP.get(dl_url, timeout=22.0)
                if fr.status_code == 200 and len(fr.content) > 20_000:
                    return fr.content, data.get("filename") or ("audio.mp3" if mode == "audio" else "video.mp4")
        except Exception:
            continue
    return None, None

def _sc_no_drm_filter(info, *, incomplete):
    dur = info.get("duration") or 0
    if dur and dur < 30:
        return "Preview track"
    if info.get("drm"):
        return "DRM protected"
    return None

def _download_sc_or_url_sync(target: str, base_path: str, mode: str = "audio"):
    with DOWNLOAD_SEMAPHORE:
        targets_to_try = [target]
        if mode == "audio" and not target.startswith("http"):
            q_clean = target.split(":", 1)[1].strip() if ":" in target else target
            targets_to_try = [
                f"ytsearch3:{q_clean}",
                f"scsearch6:{q_clean}"
            ]

        for idx, cur_target in enumerate(targets_to_try):
            ydl_opts = {
                "outtmpl": f"{base_path}_{idx}.%(ext)s",
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                "playlistend": 5,
                "ignoreerrors": True,
                "ffmpeg_location": FFMPEG_BIN,
                "socket_timeout": 12,
                "retries": 2,
                "geo_bypass": True,
                "geo_bypass_country": "UZ",
                "http_headers": UZ_HEADERS,
                "extractor_args": {
                    "youtube": {
                        "player_client": ["android_vr", "ios", "web"]
                    }
                },
                "max_filesize": 49 * 1024 * 1024
            }
            if PROXY_URL:
                ydl_opts["proxy"] = PROXY_URL

            if mode == "audio":
                ydl_opts.update({
                    "format": "bestaudio/best",
                    "postprocessors": [{
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": "192"
                    }]
                })
                if cur_target.startswith("scsearch"):
                    ydl_opts["match_filter"] = _sc_no_drm_filter
            else:
                ydl_opts.update({
                    "format": "best[ext=mp4][filesize<48M]/bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[filesize<48M]/best",
                    "merge_output_format": "mp4"
                })

            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info = ydl.extract_info(cur_target, download=True)
                    if not info:
                        continue
                    if "entries" in info:
                        valid_entries = [e for e in (info["entries"] or []) if e]
                        info = valid_entries[0] if valid_entries else None
                    if not info:
                        continue
                    title = info.get("title") or "Media"
                    dur = int(info.get("duration") or 0)
                    prefix = f"{os.path.basename(base_path)}_{idx}"
                    for fn in os.listdir("downloads"):
                        if fn.startswith(prefix) and not fn.endswith(".part"):
                            full_p = os.path.join("downloads", fn)
                            if os.path.getsize(full_p) > 20_000:
                                return full_p, title, dur
            except Exception:
                continue

        return None, "Media", 0

def download_file_turbo(target: str, base_path: str, mode: str = "audio"):
    return DL_POOL.submit(_download_sc_or_url_sync, target, base_path, mode).result(timeout=90)

# ==========================================
# 6. FOYDALANUVCHI, KESH, ADMIN VA OBUNA FUNKSIYALARI
# ==========================================
def register_chat(chat_id: int, chat_type: str = "private", username: str = ""):
    now = time.time()
    uname = (username or "").lstrip("@").lower()
    with MEM_LOCK:
        MEM["total_reqs"] += 1
        u = MEM["users"].get(chat_id)
        if not u:
            u = {
                "chat_type": chat_type,
                "username": uname,
                "lang": "uz",
                "is_banned": 0,
                "is_left": 0,
                "joined_ts": now,
                "last_active": now
            }
            MEM["users"][chat_id] = u
        else:
            u["chat_type"] = chat_type
            if uname:
                u["username"] = uname
            if not u.get("lang"):
                u["lang"] = "uz"
            u["is_left"] = 0
            u["last_active"] = now
        SYNC_QUEUE["users"][chat_id] = (
            chat_id, u["chat_type"], u["username"], u["lang"],
            u["is_banned"], u["is_left"], u["joined_ts"], u["last_active"]
        )

def set_user_lang(user_id: int, lang: str, username: str = ""):
    now = time.time()
    uname = (username or "").lstrip("@").lower()
    with MEM_LOCK:
        u = MEM["users"].get(user_id)
        if not u:
            u = {
                "chat_type": "private", "username": uname, "lang": lang,
                "is_banned": 0, "is_left": 0, "joined_ts": now, "last_active": now
            }
            MEM["users"][user_id] = u
        else:
            u["lang"] = lang
            if uname:
                u["username"] = uname
            u["last_active"] = now
        SYNC_QUEUE["users"][user_id] = (
            user_id, u["chat_type"], u["username"], u["lang"],
            u["is_banned"], u["is_left"], u["joined_ts"], u["last_active"]
        )

def mark_user_left_status(user_id: int, is_left: int):
    now = time.time()
    with MEM_LOCK:
        u = MEM["users"].get(user_id)
        if u:
            u["is_left"] = is_left
            SYNC_QUEUE["users"][user_id] = (
                user_id, u["chat_type"], u.get("username", ""), u["lang"],
                u["is_banned"], is_left, u["joined_ts"], now
            )

def is_user_banned(user_id: int) -> bool:
    if is_admin(user_id):
        return False
    with MEM_LOCK:
        u = MEM["users"].get(user_id)
        return bool(u and u.get("is_banned") == 1)

def is_admin(user_id: int) -> bool:
    if user_id == SUPER_ADMIN_ID and SUPER_ADMIN_ID != 0:
        return True
    with MEM_LOCK:
        return user_id in MEM["admins"]

def get_admins():
    with MEM_LOCK:
        return list(MEM["admins"].items())

def add_admin_db(user_id: int, name: str):
    with MEM_LOCK:
        MEM["admins"][user_id] = name
    exec_immediate_pg("INSERT INTO admins (user_id, name) VALUES (%s, %s) ON CONFLICT (user_id) DO UPDATE SET name = EXCLUDED.name", (user_id, name))

def remove_admin_db(user_id: int):
    with MEM_LOCK:
        MEM["admins"].pop(user_id, None)
    exec_immediate_pg("DELETE FROM admins WHERE user_id = %s", (user_id,))

def is_show_bot_tag() -> bool:
    with MEM_LOCK:
        return MEM["settings"].get("show_bot_tag", "1") == "1"

def toggle_show_bot_tag() -> bool:
    with MEM_LOCK:
        new_val = "0" if MEM["settings"].get("show_bot_tag", "1") == "1" else "1"
        MEM["settings"]["show_bot_tag"] = new_val
    exec_immediate_pg("INSERT INTO settings (k, v) VALUES ('show_bot_tag', %s) ON CONFLICT (k) DO UPDATE SET v = EXCLUDED.v", (new_val,))
    return new_val == "1"

def build_media_caption(prefix_line: str = "", ad_line: str = "") -> str:
    parts = []
    if prefix_line:
        parts.append(prefix_line)
    if is_show_bot_tag():
        parts.append(f"📥 @{esc(get_bot_username())}")
    if ad_line:
        parts.append(ad_line.strip())
    return "\n".join(parts).strip()

def get_cached_media(cache_id: str, fallback_title: str = ""):
    with MEM_LOCK:
        hit = MEM["media_cache"].get(cache_id)
        if hit:
            MEM["media_cache"].move_to_end(cache_id)
            return hit
        if fallback_title:
            nk = normalize_title_key(fallback_title)
            hit2 = MEM["title_cache"].get(nk)
            if hit2:
                MEM["title_cache"].move_to_end(nk)
                return hit2
    return None

def save_cached_media(cache_id: str, file_id: str, media_type: str, title: str):
    with MEM_LOCK:
        _lru_set(MEM["media_cache"], cache_id, (file_id, media_type, title), MAX_MEDIA_CACHE)
        nk = normalize_title_key(title)
        if nk:
            _lru_set(MEM["title_cache"], nk, (file_id, media_type, title), MAX_MEDIA_CACHE)
        SYNC_QUEUE["media_cache"][cache_id] = (file_id, media_type, title)

def get_user_favorites(user_id: int):
    with MEM_LOCK:
        favs = MEM["favorites"].get(user_id, [])
        return [
            {
                "id": f["url"],
                "title": f["title"],
                "raw_title": f["title"],
                "performer": "",
                "url": f["url"],
                "duration": "",
                "dur_sec": 0,
                "source": "direct" if f["url"].startswith("http") and "youtube" not in f["url"] else "yt"
            }
            for f in favs
        ]

def toggle_favorite_db(user_id: int, title: str, url: str) -> bool:
    now = time.time()
    with MEM_LOCK:
        lst = MEM["favorites"].setdefault(user_id, [])
        exists = next((x for x in lst if x["url"] == url), None)
        if exists:
            lst.remove(exists)
            added = False
        else:
            lst.insert(0, {"url": url, "title": title, "created_ts": now})
            added = True
    if added:
        exec_immediate_pg(
            "INSERT INTO favorites (user_id, url, title, created_ts) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (user_id, url, title, now)
        )
    else:
        exec_immediate_pg("DELETE FROM favorites WHERE user_id = %s AND url = %s", (user_id, url))
    return added

def get_all_targets():
    with MEM_LOCK:
        return [
            uid for uid, u in MEM["users"].items()
            if u.get("is_left", 0) == 0 and u.get("is_banned", 0) == 0
        ]

# ==========================================
# 7. MAJBURIY OBUNA (0.000s RAM + FONDA DOIMIY TEKSHIRUV)
# ==========================================
def get_channels_ram():
    with MEM_LOCK:
        return [dict(c) for c in MEM["channels"].values()]

def add_channel(channel_id: str, title: str, channel_type: str, invite_link: str, target_limit: int = 0):
    token = generate_stat_token("ch")
    with MEM_LOCK:
        MEM["channels"][channel_id] = {
            "channel_id": channel_id, "title": title, "channel_type": channel_type,
            "invite_link": invite_link, "target_limit": target_limit,
            "current_count": 0, "shown_count": 0, "stat_token": token
        }
        MEM["sub_ttl"].clear()
    exec_immediate_pg(
        """
        INSERT INTO channels (channel_id, title, channel_type, invite_link, target_limit, current_count, shown_count, stat_token)
        VALUES (%s, %s, %s, %s, %s, 0, 0, %s)
        ON CONFLICT (channel_id) DO UPDATE SET title = EXCLUDED.title, invite_link = EXCLUDED.invite_link, target_limit = EXCLUDED.target_limit
        """,
        (channel_id, title, channel_type, invite_link, target_limit, token)
    )
    return token

def remove_channel(channel_id: str):
    with MEM_LOCK:
        MEM["channels"].pop(channel_id, None)
        MEM["sub_ttl"].clear()
    exec_immediate_pg("DELETE FROM channels WHERE channel_id = %s", (channel_id,))

def _check_single_channel_member(user_obj, ch: dict):
    uid = user_obj.id
    cid = ch["channel_id"]
    ctype = ch["channel_type"]
    if ctype == "request":
        with MEM_LOCK:
            if (uid, str(cid)) in MEM["join_requests"]:
                return True, ch
            already = any(l["channel_id"] == cid and l["user_id"] == uid for l in MEM["sub_logs"])
        if already:
            return True, ch
    try:
        member = bot.get_chat_member(cid, uid)
        if member.status in ("member", "administrator", "creator"):
            return True, ch
    except Exception:
        pass
    return False, ch

def _refresh_sub_in_bg(user_obj):
    uid = user_obj.id
    channels = get_channels_ram()
    if not channels:
        return
    not_sub = []
    for ch in channels:
        ok, _ = _check_single_channel_member(user_obj, ch)
        if not ok:
            not_sub.append(ch)
    with MEM_LOCK:
        MEM["sub_ttl"][uid] = (time.time(), not_sub)

def check_subscription_fast(user_obj, force_fresh: bool = False):
    uid = user_obj.id
    if is_admin(uid):
        return []
    channels = get_channels_ram()
    if not channels:
        return []

    now = time.time()
    if not force_fresh:
        with MEM_LOCK:
            ttl_entry = MEM["sub_ttl"].get(uid)
            if ttl_entry:
                ts, cached_not_sub = ttl_entry
                if not cached_not_sub:
                    if now - ts > 20.0:
                        MEM["sub_ttl"][uid] = (now, cached_not_sub)
                        FAST_POOL.submit(_refresh_sub_in_bg, user_obj)
                    return []
                elif now - ts < 5.0:
                    return cached_not_sub

    futs = [FAST_POOL.submit(_check_single_channel_member, user_obj, ch) for ch in channels]
    not_sub = []
    for f in futs:
        try:
            ok, ch = f.result(timeout=4.0)
            if ok:
                cid = ch["channel_id"]
                with MEM_LOCK:
                    already = any(l["channel_id"] == cid and l["user_id"] == uid for l in MEM["sub_logs"])
                    if not already:
                        ch_ref = MEM["channels"].get(cid)
                        if ch_ref:
                            ch_ref["current_count"] += 1
                            SYNC_QUEUE["ch_joined"][cid] = SYNC_QUEUE["ch_joined"].get(cid, 0) + 1
                            log_item = {
                                "channel_id": cid,
                                "user_id": uid,
                                "first_name": getattr(user_obj, "first_name", "") or "User",
                                "username": getattr(user_obj, "username", "") or "",
                                "subscribed_at": time.strftime("%Y-%m-%d %H:%M:%S")
                            }
                            MEM["sub_logs"].append(log_item)
                            SYNC_QUEUE["sub_logs"].append(log_item)
                            if ch_ref["target_limit"] > 0 and ch_ref["current_count"] >= ch_ref["target_limit"]:
                                remove_channel(cid)
            else:
                not_sub.append(ch)
                cid = ch["channel_id"]
                with MEM_LOCK:
                    ch_ref = MEM["channels"].get(cid)
                    if ch_ref:
                        ch_ref["shown_count"] += 1
                        SYNC_QUEUE["ch_shown"][cid] = SYNC_QUEUE["ch_shown"].get(cid, 0) + 1
        except Exception:
            pass

    with MEM_LOCK:
        MEM["sub_ttl"][uid] = (now, not_sub)
    return not_sub

@bot.chat_join_request_handler()
def handle_join_request(req: types.ChatJoinRequest):
    cid = str(req.chat.id)
    uid = req.from_user.id
    with MEM_LOCK:
        MEM["join_requests"].add((uid, cid))
        MEM["sub_ttl"].pop(uid, None)

@bot.chat_member_handler()
def handle_chat_member_update(update: types.ChatMemberUpdated):
    cid = str(update.chat.id)
    uid = update.new_chat_member.user.id
    status = update.new_chat_member.status
    with MEM_LOCK:
        if cid in MEM["channels"]:
            if status in ("left", "kicked"):
                MEM["join_requests"].discard((uid, cid))
            MEM["sub_ttl"].pop(uid, None)

def sub_keyboard(user_id: int, not_sub: list):
    kb = types.InlineKeyboardMarkup(row_width=1)
    for ch in not_sub:
        kb.add(types.InlineKeyboardButton(text=f"➕ {ch['title']}", url=ch["invite_link"]))
    kb.add(types.InlineKeyboardButton(text=t(user_id, "sub_check"), callback_data="check_sub"))
    return kb

def gate_user(message: types.Message) -> bool:
    uid = message.from_user.id
    register_chat(message.chat.id, message.chat.type, getattr(message.from_user, "username", ""))
    if is_user_banned(uid):
        return False
    if message.chat.type == "private":
        not_sub = check_subscription_fast(message.from_user)
        if not_sub:
            bot.send_message(message.chat.id, t(uid, "sub_req"), reply_markup=sub_keyboard(uid, not_sub), parse_mode="HTML")
            return False
        threading.Thread(target=maybe_send_popup_ad, args=(message.chat.id, uid), daemon=True).start()
    return True

def get_detailed_stats():
    now = time.time()
    with MEM_LOCK:
        users = list(MEM["users"].values())
        total_priv = sum(1 for u in users if u["chat_type"] == "private")
        left_priv = sum(1 for u in users if u["chat_type"] == "private" and u["is_left"] == 1)
        alive_priv = total_priv - left_priv
        banned_cnt = sum(1 for u in users if u["is_banned"] == 1)

        total_grp = sum(1 for u in users if u["chat_type"] != "private")
        left_grp = sum(1 for u in users if u["chat_type"] != "private" and u["is_left"] == 1)
        alive_grp = total_grp - left_grp

        joined_24h = sum(1 for u in users if u["chat_type"] == "private" and (now - u["joined_ts"] <= 86400))
        joined_7d = sum(1 for u in users if u["chat_type"] == "private" and (now - u["joined_ts"] <= 7 * 86400))
        joined_30d = sum(1 for u in users if u["chat_type"] == "private" and (now - u["joined_ts"] <= 30 * 86400))

        active_24h = sum(1 for u in users if u["chat_type"] == "private" and (now - u["last_active"] <= 86400))
        active_7d = sum(1 for u in users if u["chat_type"] == "private" and (now - u["last_active"] <= 7 * 86400))
        active_30d = sum(1 for u in users if u["chat_type"] == "private" and (now - u["last_active"] <= 30 * 86400))

        ad_views = sum(a["current_views"] for a in MEM["ads"].values())
        return {
            "total_priv": total_priv, "alive_priv": alive_priv, "left_priv": left_priv, "banned_cnt": banned_cnt,
            "total_grp": total_grp, "alive_grp": alive_grp, "left_grp": left_grp,
            "joined_24h": joined_24h, "joined_7d": joined_7d, "joined_30d": joined_30d,
            "active_24h": active_24h, "active_7d": active_7d, "active_30d": active_30d,
            "total_reqs": MEM["total_reqs"], "cached": len(MEM["media_cache"]),
            "ad_views": ad_views, "total_subs": len(MEM["sub_logs"])
        }

def get_channel_live_report(cid: str, limit_logs: int = 12, include_users: bool = True):
    with MEM_LOCK:
        ch = MEM["channels"].get(cid)
        if not ch:
            return None
        logs = [l for l in reversed(MEM["sub_logs"]) if l["channel_id"] == cid][:limit_logs]

    shown = ch["shown_count"]
    joined = ch["current_count"]
    conv = f"{round((joined / shown) * 100, 1)}%" if shown > 0 else "0%"
    lim_txt = f"{joined} / {ch['target_limit']}" if ch["target_limit"] > 0 else f"{joined} / ∞"

    lines = [
        f"📡 <b>Kanal Statistikasi: {esc(ch['title'])}</b>\n",
        f"👁 Ko'rganlar: <b>{shown}</b>",
        f"✅ Obuna bo'lganlar: <b>{lim_txt}</b>",
        f"📈 Konversiya: <b>{conv}</b>",
        f"🕒 Real-time vaqt: <code>{time.strftime('%H:%M:%S')}</code>"
    ]
    if include_users and logs:
        lines.append("\n👥 <b>Oxirgi obuna bo'lganlar:</b>")
        for l in logs:
            un = f" (@{l['username']})" if l["username"] else ""
            lines.append(f"• {esc(l['first_name'])}{esc(un)} — <code>{l['subscribed_at']}</code>")
    return "\n".join(lines)

def build_client_token_report(token: str):
    now = time.time()
    with MEM_LOCK:
        ad = next((dict(a) for a in MEM["ads"].values() if a["stat_token"] == token), None)
        ch = next((dict(c) for c in MEM["channels"].values() if c["stat_token"] == token), None)

    if ad:
        is_live = (
            ad["is_active"] == 1
            and (ad["expires_at"] == 0 or now < ad["expires_at"])
            and (ad["max_views"] == 0 or ad["current_views"] < ad["max_views"])
        )
        status = "🟢 Faol" if is_live else "🔴 Yakunlangan"
        pct = f"{min(100, round((ad['current_views'] / ad['max_views']) * 100, 1))}%" if ad["max_views"] > 0 else "—"
        rem_time = f"{max(0, round((ad['expires_at'] - now) / 3600, 1))} soat" if ad["expires_at"] > 0 else "Cheksiz"
        rem_views = max(0, ad["max_views"] - ad["current_views"]) if ad["max_views"] > 0 else "∞"
        clicks_cnt = int(ad.get("clicks") or 0)
        ctr = f"{round((clicks_cnt / ad['current_views']) * 100, 1)}%" if ad["current_views"] > 0 and clicks_cnt > 0 else "—"

        lines = [
            f"📊 <b>Real-Time Reklama Statistikasi #{ad['id']}</b>\n",
            f"📌 Holat: <b>{status}</b>",
            f"📝 Matn: <b>{esc(ad['text'])}</b>",
            f"👁 Ko'rishlar: <b>{ad['current_views']}</b> / <b>{ad['max_views'] if ad['max_views'] > 0 else '∞'}</b> ({pct})",
            f"📉 Qolgan ko'rishlar: <b>{rem_views}</b>",
        ]
        if clicks_cnt > 0:
            lines.append(f"🖱 Havolaga o'tishlar: <b>{clicks_cnt}</b> (CTR: <b>{ctr}</b>)")
        lines.append(f"⏳ Qolgan vaqt: <b>{rem_time}</b>")
        lines.append(f"🕒 Real-time vaqt: <code>{time.strftime('%H:%M:%S')}</code>")
        return "\n".join(lines)

    if ch:
        return get_channel_live_report(ch["channel_id"], limit_logs=10, include_users=True)
    return None

def generate_excel_csv_bytes(scope: str = "all"):
    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=";")

    with MEM_LOCK:
        ads_list = sorted(MEM["ads"].values(), key=lambda x: x["id"], reverse=True)
        ch_list = list(MEM["channels"].values())
        logs_list = list(reversed(MEM["sub_logs"]))

    if scope == "all":
        st = get_detailed_stats()
        writer.writerow(["=== BOT UMUMIY STATISTIKASI ==="])
        writer.writerow(["Ko'rsatkich", "Qiymat"])
        writer.writerow(["Jami shaxsiy foydalanuvchilar", st["total_priv"]])
        writer.writerow(["Hozirda faol (tirik) foydalanuvchilar", st["alive_priv"]])
        writer.writerow(["Chiqib ketgan / bloklagan foydalanuvchilar", st["left_priv"]])
        writer.writerow(["Admin bloklaganlar", st["banned_cnt"]])
        writer.writerow(["Jami guruhlar", st["total_grp"]])
        writer.writerow(["Faol guruhlar", st["alive_grp"]])
        writer.writerow(["Chiqib ketgan guruhlar", st["left_grp"]])
        writer.writerow(["Bugun (24s) qo'shilganlar", st["joined_24h"]])
        writer.writerow(["Shu hafta (7k) qo'shilganlar", st["joined_7d"]])
        writer.writerow(["Shu oy (30k) qo'shilganlar", st["joined_30d"]])
        writer.writerow(["Bugun faol foydalanuvchilar", st["active_24h"]])
        writer.writerow(["7 kunda faol foydalanuvchilar", st["active_7d"]])
        writer.writerow(["30 kunda faol foydalanuvchilar", st["active_30d"]])
        writer.writerow(["Jami so'rovlar", st["total_reqs"]])
        writer.writerow(["Keshdagi fayllar", st["cached"]])
        writer.writerow([])
        writer.writerow(["=== REKLAMALAR STATISTIKASI ==="])
        writer.writerow(["ID", "Turi", "Media", "Matn", "Havola", "Ko'rishlar", "Limit", "Holat"])
        for r in ads_list:
            writer.writerow([r["id"], r["ad_type"], r["media_type"], r["text"], r["url"], r["current_views"], r["max_views"] if r["max_views"] > 0 else "Cheksiz", "Faol" if r["is_active"] == 1 else "Tugagan"])
        writer.writerow([])
        writer.writerow(["=== MAJBURIY OBUNA KANALLARI ==="])
        writer.writerow(["Kanal ID", "Nomi", "Turi", "Ko'rganlar", "Obuna bo'lganlar", "Limit", "Konversiya (%)"])
        for c in ch_list:
            shown = c["shown_count"]
            conv = round((c["current_count"] / shown) * 100, 2) if shown > 0 else 0
            writer.writerow([c["channel_id"], c["title"], c["channel_type"], shown, c["current_count"], c["target_limit"] if c["target_limit"] > 0 else "Cheksiz", conv])
        writer.writerow([])
        writer.writerow(["=== OBUNA BO'LGAN FOYDALANUVCHILAR LOGI ==="])
        writer.writerow(["Kanal ID", "User ID", "Ism", "Username", "Sana va Vaqt"])
        for l in logs_list:
            writer.writerow([l["channel_id"], l["user_id"], l["first_name"], l["username"], l["subscribed_at"]])

    elif scope.startswith("ad_"):
        r = next((a for a in ads_list if a["stat_token"] == scope), None)
        if not r:
            return None, None
        writer.writerow(["Reklama ID", "Turi", "Matn", "Havola", "Ko'rishlar", "Limit", "Holat"])
        writer.writerow([r["id"], r["ad_type"], r["text"], r["url"], r["current_views"], r["max_views"] if r["max_views"] > 0 else "Cheksiz", "Faol" if r["is_active"] == 1 else "Tugagan"])

    elif scope.startswith("ch_"):
        c = next((x for x in ch_list if x["stat_token"] == scope), None)
        if not c:
            return None, None
        shown = c["shown_count"]
        conv = round((c["current_count"] / shown) * 100, 2) if shown > 0 else 0
        writer.writerow(["Kanal", "Turi", "Ko'rganlar", "Obuna bo'lganlar", "Limit", "Konversiya (%)"])
        writer.writerow([c["title"], c["channel_type"], shown, c["current_count"], c["target_limit"] if c["target_limit"] > 0 else "Cheksiz", conv])
        writer.writerow([])
        writer.writerow(["User ID", "Ism", "Username", "Obuna vaqti"])
        for l in logs_list:
            if l["channel_id"] == c["channel_id"]:
                writer.writerow([l["user_id"], l["first_name"], l["username"], l["subscribed_at"]])

    raw_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
    bio = io.BytesIO(raw_bytes)
    bio.name = f"statistika_{scope}_{time.strftime('%Y%m%d_%H%M')}.csv"
    return bio, bio.name

@bot.callback_query_handler(func=lambda call: call.data.startswith("export_xl:"))
def export_xl_cb(call: types.CallbackQuery):
    scope = call.data.split(":", 1)[1]
    if scope == "all" and not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "❌ Ruxsat yo'q.", show_alert=True)
        return
    bio, fname = generate_excel_csv_bytes(scope)
    if not bio:
        bot.answer_callback_query(call.id, "❌ Ma'lumot topilmadi.", show_alert=True)
        return
    bot.answer_callback_query(call.id, "📥 Excel fayl tayyorlandi!")
    bot.send_document(call.message.chat.id, bio, visible_file_name=fname, caption="📊 <b>Excel Statistika hisoboti</b>", parse_mode="HTML")

@bot.callback_query_handler(func=lambda call: call.data.startswith("refresh_stat:"))
def refresh_stat_cb(call: types.CallbackQuery):
    target_key = call.data.split(":", 1)[1]
    if target_key.startswith(("ad_", "ch_")):
        report = build_client_token_report(target_key)
    else:
        report = get_channel_live_report(target_key, limit_logs=12, include_users=True)
    if not report:
        bot.answer_callback_query(call.id, "❌ Statistika topilmadi.", show_alert=True)
        return
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(text=t(call.from_user.id, "refresh"), callback_data=f"refresh_stat:{target_key}"))
    if target_key.startswith(("ad_", "ch_")):
        markup.add(types.InlineKeyboardButton(text=t(call.from_user.id, "excel_btn"), callback_data=f"export_xl:{target_key}"))
    try:
        bot.edit_message_text(report, call.message.chat.id, call.message.message_id, reply_markup=markup, parse_mode="HTML")
        bot.answer_callback_query(call.id, "✅ Yangilandi!")
    except Exception:
        bot.answer_callback_query(call.id)

# ==========================================
# 8. 0.000s REKLAMA TIZIMI
# ==========================================
def add_ad_db(ad_type: str, text: str, url: str = "", max_views: int = 0, hours: float = 0, is_fallback: int = 0, media_type: str = "text", media_file_id: str = ""):
    expires_at = (time.time() + hours * 3600) if hours > 0 else 0.0
    token = generate_stat_token("ad")
    clean_url = url.strip() if ad_type == "popup" else (normalize_tg_url(url) if url else "")

    with MEM_LOCK:
        ad_id = (max(MEM["ads"].keys()) + 1) if MEM["ads"] else 1
        MEM["ads"][ad_id] = {
            "id": ad_id, "ad_type": ad_type, "text": text, "url": clean_url,
            "media_type": media_type, "media_file_id": media_file_id,
            "max_views": max_views, "current_views": 0, "clicks": 0,
            "expires_at": expires_at, "is_fallback": is_fallback,
            "is_active": 1, "stat_token": token
        }

    exec_immediate_pg(
        """
        INSERT INTO ads (id, ad_type, text, url, media_type, media_file_id, max_views, current_views, clicks, expires_at, is_fallback, is_active, stat_token)
        VALUES (%s, %s, %s, %s, %s, %s, %s, 0, 0, %s, %s, 1, %s)
        ON CONFLICT (id) DO UPDATE SET text = EXCLUDED.text, url = EXCLUDED.url
        """,
        (ad_id, ad_type, text, clean_url, media_type, media_file_id, max_views, expires_at, is_fallback, token)
    )
    return token

def delete_ad_db(ad_id: int):
    with MEM_LOCK:
        MEM["ads"].pop(ad_id, None)
        SYNC_QUEUE["ad_views"].pop(ad_id, None)
    exec_immediate_pg("DELETE FROM ads WHERE id = %s", (ad_id,))

def get_all_ads_with_stats():
    now = time.time()
    expired_ids = []
    with MEM_LOCK:
        for a in MEM["ads"].values():
            if a["is_active"] == 1 and ((a["expires_at"] > 0 and now >= a["expires_at"]) or (a["max_views"] > 0 and a["current_views"] >= a["max_views"])):
                a["is_active"] = 0
                expired_ids.append(a["id"])
        result = sorted([dict(a) for a in MEM["ads"].values()], key=lambda x: x["id"], reverse=True)
    for eid in expired_ids:
        exec_immediate_pg("UPDATE ads SET is_active = 0 WHERE id = %s", (eid,))
    return result

def pick_ad(ad_type: str):
    ads = [a for a in get_all_ads_with_stats() if a["is_active"] == 1]
    if ad_type == "popup":
        pool = [a for a in ads if a["ad_type"] == "popup"]
    else:
        primary = [a for a in ads if a["ad_type"] == ad_type and a["is_fallback"] == 0]
        fallback = [a for a in ads if a["ad_type"] != "popup" and (a["is_fallback"] == 1 or a["ad_type"] == ad_type)]
        pool = primary if primary else fallback

    if not pool:
        return None
    chosen = random.choice(pool)
    with MEM_LOCK:
        ad_ref = MEM["ads"].get(chosen["id"])
        if ad_ref:
            ad_ref["current_views"] += 1
            SYNC_QUEUE["ad_views"][chosen["id"]] = SYNC_QUEUE["ad_views"].get(chosen["id"], 0) + 1
    return chosen

def maybe_send_popup_ad(chat_id: int, user_id: int):
    if is_admin(user_id):
        return
    now = time.time()
    with MEM_LOCK:
        last_ts = MEM["popup_cd"].get(user_id, 0)
        if now - last_ts < 900:
            return
    ad = pick_ad("popup")
    if not ad:
        return
    with MEM_LOCK:
        MEM["popup_cd"][user_id] = now

    markup = parse_url_buttons_text(ad["url"])
    mtype = ad.get("media_type", "text")
    fid = ad.get("media_file_id", "")
    caption_txt = ad["text"] if ad["text"] != "-" else None

    try:
        if mtype == "photo" and fid:
            bot.send_photo(chat_id, fid, caption=caption_txt, reply_markup=markup, parse_mode="HTML")
        elif mtype == "video" and fid:
            bot.send_video(chat_id, fid, caption=caption_txt, reply_markup=markup, parse_mode="HTML")
        elif mtype == "animation" and fid:
            bot.send_animation(chat_id, fid, caption=caption_txt, reply_markup=markup, parse_mode="HTML")
        elif mtype == "document" and fid:
            bot.send_document(chat_id, fid, caption=caption_txt, reply_markup=markup, parse_mode="HTML")
        elif mtype == "audio" and fid:
            bot.send_audio(chat_id, fid, caption=caption_txt, reply_markup=markup, parse_mode="HTML")
        elif mtype == "voice" and fid:
            bot.send_voice(chat_id, fid, caption=caption_txt, reply_markup=markup, parse_mode="HTML")
        elif caption_txt:
            bot.send_message(chat_id, caption_txt, reply_markup=markup, parse_mode="HTML", disable_web_page_preview=False)
    except Exception:
        pass

def get_caption_ad_line() -> str:
    ad = pick_ad("caption")
    if not ad:
        return ""
    safe_url = normalize_tg_url(ad["url"]) if ad["url"] else ""
    if safe_url:
        return f"\n<a href=\"{esc(safe_url)}\">{esc(ad['text'])}</a>"
    return f"\n{esc(ad['text'])}"

def get_banner_ad_line() -> str:
    ad = pick_ad("banner")
    if not ad:
        return ""
    safe_url = normalize_tg_url(ad["url"]) if ad["url"] else ""
    if safe_url:
        return f"\n\n✨ <a href=\"{esc(safe_url)}\">{esc(ad['text'])}</a>"
    return f"\n\n✨ {esc(ad['text'])}"

def get_ad_button():
    ad = pick_ad("button")
    if ad and ad.get("url") and ad.get("text"):
        safe_url = normalize_tg_url(ad["url"])
        if safe_url.startswith(("http://", "https://")) and len(safe_url) > 10:
            return types.InlineKeyboardButton(text=ad["text"][:40], url=safe_url)
    return None

# ==========================================
# 9. /START, /LANG, /TOP, /FAV
# ==========================================
def get_admin_reply_keyboard():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.add(types.KeyboardButton("👑 Admin Panel"))
    return kb

def send_home_menu(chat_id: int, user_id: int, is_private: bool):
    bot_username = get_bot_username()
    text = t(user_id, "start_msg", bot_user=esc(bot_username))
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton(text=t(user_id, "inline_try_btn"), switch_inline_query=" "),
        types.InlineKeyboardButton(text=t(user_id, "add_group"), url=f"https://t.me/{bot_username}?startgroup=true")
    )
    ad_btn = get_ad_button()
    if ad_btn:
        markup.add(ad_btn)
    if is_private and is_admin(user_id):
        bot.send_message(chat_id, "👑 <b>Admin menyusi faollashtirildi.</b>", reply_markup=get_admin_reply_keyboard(), parse_mode="HTML")
    bot.send_message(chat_id, text, reply_markup=markup, parse_mode="HTML")

@bot.message_handler(commands=["lang"])
def lang_cmd(message: types.Message):
    register_chat(message.chat.id, message.chat.type, getattr(message.from_user, "username", ""))
    if is_user_banned(message.from_user.id):
        return
    bot.send_message(message.chat.id, t(message.from_user.id, "choose_lang"), reply_markup=lang_keyboard(), parse_mode="HTML")

@bot.callback_query_handler(func=lambda call: call.data.startswith("set_lang:"))
def set_lang_cb(call: types.CallbackQuery):
    lang_code = call.data.split(":", 1)[1]
    uid = call.from_user.id
    set_user_lang(uid, lang_code, getattr(call.from_user, "username", ""))
    setup_user_commands(uid, lang_code)
    bot.answer_callback_query(call.id, "✅")
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass
    bot.send_message(call.message.chat.id, t(uid, "lang_saved"), parse_mode="HTML")
    not_sub = check_subscription_fast(call.from_user, force_fresh=True)
    if not_sub:
        bot.send_message(call.message.chat.id, t(uid, "sub_req"), reply_markup=sub_keyboard(uid, not_sub), parse_mode="HTML")
    else:
        send_home_menu(call.message.chat.id, uid, is_private=(call.message.chat.type == "private"))

@bot.message_handler(commands=["start"])
def start_cmd(message: types.Message):
    uid = message.from_user.id
    register_chat(message.chat.id, message.chat.type, getattr(message.from_user, "username", ""))
    if is_user_banned(uid):
        return

    parts = message.text.split(maxsplit=1)
    if message.chat.type == "private" and len(parts) == 2:
        param = parts[1].strip()
        if param.startswith("stat_"):
            token = param.replace("stat_", "", 1).strip()
            report = build_client_token_report(token)
            if report:
                markup = types.InlineKeyboardMarkup()
                markup.add(types.InlineKeyboardButton(text=t(uid, "refresh"), callback_data=f"refresh_stat:{token}"))
                markup.add(types.InlineKeyboardButton(text=t(uid, "excel_btn"), callback_data=f"export_xl:{token}"))
                bot.send_message(message.chat.id, report, reply_markup=markup, parse_mode="HTML")
                return
            bot.send_message(message.chat.id, "❌ <b>Statistika havolasi topilmadi yoki eskirgan.</b>", parse_mode="HTML")
            return
        elif param == "shazam":
            if gate_user(message):
                bot.send_message(message.chat.id, t(uid, "shazam_prompt"), parse_mode="HTML")
            return

    if message.chat.type == "private":
        not_sub = check_subscription_fast(message.from_user)
        if not_sub:
            bot.send_message(message.chat.id, t(uid, "sub_req"), reply_markup=sub_keyboard(uid, not_sub), parse_mode="HTML")
            return

    send_home_menu(message.chat.id, uid, is_private=(message.chat.type == "private"))

def get_country_info(code: str):
    for c in TOP_COUNTRIES:
        if c["code"] == code:
            return c
    return TOP_COUNTRIES[0]

def get_country_top_songs(country_code: str):
    now = time.time()
    cached = TOP_COUNTRY_CACHE.get(country_code)
    if cached and (now - cached["ts"] < TOP_CACHE_TTL) and cached["entries"]:
        return cached["entries"]

    lock = TOP_FETCH_LOCKS.setdefault(country_code, threading.Lock())
    with lock:
        now = time.time()
        cached = TOP_COUNTRY_CACHE.get(country_code)
        if cached and (now - cached["ts"] < TOP_CACHE_TTL) and cached["entries"]:
            return cached["entries"]

        c_info = get_country_info(country_code)
        combined = []
        seen = set()

        futs = []
        for q in c_info.get("queries", [])[:4]:
            futs.append(FAST_POOL.submit(_src_hitmotop_host, "https://uz.hitmotop.com", q, 10))
            futs.append(FAST_POOL.submit(_src_hitmotop_host, "https://rus.hitmotop.com", q, 10))
            futs.append(FAST_POOL.submit(_src_audius, q, 8))
            futs.append(FAST_POOL.submit(_src_itunes, q, "UZ" if country_code == "uz" else "US", 10))

        try:
            for fut in as_completed(futs, timeout=3.0):
                try:
                    for it in (fut.result() or []):
                        nk = normalize_title_key(it["title"])
                        if nk and nk not in seen:
                            seen.add(nk)
                            combined.append(it)
                        if len(combined) >= 30:
                            break
                except Exception:
                    continue
        except Exception:
            pass

        final_list = combined[:30]
        if final_list:
            TOP_COUNTRY_CACHE[country_code] = {"ts": time.time(), "entries": final_list}
        elif cached and cached["entries"]:
            return cached["entries"]
        return final_list

def open_top_for_country(chat_id: int, user_id: int, country_code: str = "uz", edit_msg_id: int = None):
    c_info = get_country_info(country_code)
    lang = get_user_lang(user_id)
    c_name = c_info.get(f"name_{lang}", c_info["name_uz"])

    entries = get_country_top_songs(country_code)
    if not entries:
        bot.send_message(chat_id, t(user_id, "search_not_found"), parse_mode="HTML")
        return

    header_title = t(user_id, "top_header", flag=c_info["flag"], country=c_name)
    _lru_set(
        SEARCH_CACHE,
        f"srch_{user_id}",
        {"query": header_title, "entries": entries, "mode": "top", "country": country_code},
        MAX_SESSION_CACHE
    )
    text, markup = build_search_page(user_id, page=0)
    if edit_msg_id:
        try:
            bot.edit_message_text(text, chat_id, edit_msg_id, reply_markup=markup, parse_mode="HTML")
            prefetch_top_results(entries)
            return
        except Exception:
            pass
    bot.send_message(chat_id, text, reply_markup=markup, parse_mode="HTML")
    prefetch_top_results(entries)

@bot.message_handler(commands=["top"])
def top_cmd(message: types.Message):
    if not gate_user(message):
        return
    open_top_for_country(message.chat.id, message.from_user.id, country_code="uz")

@bot.callback_query_handler(func=lambda call: call.data.startswith("top_cnt:"))
def top_country_cb(call: types.CallbackQuery):
    uid = call.from_user.id
    if call.message.chat.type == "private":
        not_sub = check_subscription_fast(call.from_user)
        if not_sub:
            bot.answer_callback_query(call.id, t(uid, "sub_not_yet"), show_alert=True)
            return
    country_code = call.data.split(":", 1)[1]
    bot.answer_callback_query(call.id)
    open_top_for_country(call.message.chat.id, uid, country_code=country_code, edit_msg_id=call.message.message_id)

@bot.message_handler(commands=["fav"])
def fav_cmd(message: types.Message):
    if not gate_user(message):
        return
    uid = message.from_user.id
    favs = get_user_favorites(uid)
    if not favs:
        bot.send_message(message.chat.id, t(uid, "fav_empty"), parse_mode="HTML")
        return
    _lru_set(SEARCH_CACHE, f"srch_{uid}", {'query': t(uid, "fav_title"), 'entries': favs, 'mode': 'fav'}, MAX_SESSION_CACHE)
    text, markup = build_search_page(uid, page=0)
    bot.send_message(message.chat.id, text, reply_markup=markup, parse_mode="HTML")

@bot.callback_query_handler(func=lambda call: call.data.startswith("fav_toggle:"))
def fav_toggle_cb(call: types.CallbackQuery):
    uid = call.from_user.id
    if call.message.chat.type == "private":
        not_sub = check_subscription_fast(call.from_user)
        if not_sub:
            bot.answer_callback_query(call.id, t(uid, "sub_not_yet"), show_alert=True)
            return
    fav_key = call.data.split(":", 1)[1]
    item = SEARCH_CACHE.get(fav_key)
    if not item:
        bot.answer_callback_query(call.id, t(uid, "expired"), show_alert=True)
        return
    added = toggle_favorite_db(uid, item["title"], item["url"])
    bot.answer_callback_query(call.id, t(uid, "fav_added" if added else "fav_removed"))

@bot.callback_query_handler(func=lambda call: call.data == "check_sub")
def check_sub_cb(call: types.CallbackQuery):
    uid = call.from_user.id
    register_chat(call.message.chat.id, call.message.chat.type, getattr(call.from_user, "username", ""))
    not_sub = check_subscription_fast(call.from_user, force_fresh=True)
    if not_sub:
        try:
            bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=sub_keyboard(uid, not_sub))
        except Exception:
            pass
        bot.answer_callback_query(call.id, t(uid, "sub_not_yet"), show_alert=True)
    else:
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        bot.send_message(call.message.chat.id, t(uid, "sub_ok"), parse_mode="HTML")

# ==========================================
# 10. ADMIN PANEL
# ==========================================
def admin_main_keyboard():
    tag_status = "✅ Yoqilgan" if is_show_bot_tag() else "❌ O'chirilgan"
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton(text="📊 Batafsil Statistika", callback_data="adm:stats"),
        types.InlineKeyboardButton(text="📥 Excel Hisobot", callback_data="export_xl:all"),
        types.InlineKeyboardButton(text="📢 Kanallar / Guruhlar", callback_data="adm:channels"),
        types.InlineKeyboardButton(text="📣 Reklamalar (Har qanday)", callback_data="adm:ads"),
        types.InlineKeyboardButton(text=f"🏷 Bot nomi: {tag_status}", callback_data="adm:toggle_tag"),
        types.InlineKeyboardButton(text="📨 Universal Rassilka", callback_data="adm:broadcast"),
        types.InlineKeyboardButton(text="👮‍♂️ Adminlar", callback_data="adm:admins"),
        types.InlineKeyboardButton(text="👤 User Ban/Unban", callback_data="adm:ban_menu"),
        types.InlineKeyboardButton(text="⚡ Keshni tozalash", callback_data="adm:clear_cache"),
        types.InlineKeyboardButton(text="🔄 Supabase Sync", callback_data="adm:force_sync")
    )
    return markup

def get_admin_dashboard_text():
    st = get_detailed_stats()
    tag_txt = "Ko'rinadi (@bot)" if is_show_bot_tag() else "Yashirilgan"
    return (
        f"👑 <b>Boshqaruv Paneli (0.000s RAM + Supabase)</b>\n\n"
        f"👤 Shaxsiy: <b>{st['total_priv']}</b> (🟢 Faol: <b>{st['alive_priv']}</b> | 🔴 Chiqqan: <b>{st['left_priv']}</b>)\n"
        f"👥 Guruhlar: <b>{st['total_grp']}</b> (🟢 Faol: <b>{st['alive_grp']}</b> | 🔴 Chiqqan: <b>{st['left_grp']}</b>)\n"
        f"📈 Qo'shilgan: Bugun <b>+{st['joined_24h']}</b> | 7 kun <b>+{st['joined_7d']}</b> | 30 kun <b>+{st['joined_30d']}</b>\n"
        f"⚡ Faollik: Bugun <b>{st['active_24h']}</b> | 7 kun <b>{st['active_7d']}</b> | 30 kun <b>{st['active_30d']}</b>\n"
        f"🚀 Jami so'rovlar: <b>{st['total_reqs']}</b> | 💾 Kesh: <b>{st['cached']}</b> | 👁 Reklama: <b>{st['ad_views']}</b>\n"
        f"🏷 Media tagidagi bot nomi: <b>{tag_txt}</b>"
    )

@bot.message_handler(func=lambda m: (m.text in ["/admin", "👑 Admin Panel"]) and is_admin(m.from_user.id))
def open_admin_panel(message: types.Message):
    ADMIN_STATE.pop(message.from_user.id, None)
    bot.send_message(message.chat.id, get_admin_dashboard_text(), reply_markup=admin_main_keyboard(), parse_mode="HTML")

@bot.callback_query_handler(func=lambda call: call.data.startswith("adm:") and is_admin(call.from_user.id))
def admin_callbacks(call: types.CallbackQuery):
    global BROADCAST_STOP
    uid = call.from_user.id
    action = call.data.split(":")[1]
    bot_username = get_bot_username()

    if action == "back":
        ADMIN_STATE.pop(uid, None)
        bot.edit_message_text(get_admin_dashboard_text(), call.message.chat.id, call.message.message_id, reply_markup=admin_main_keyboard(), parse_mode="HTML")

    elif action == "toggle_tag":
        state = toggle_show_bot_tag()
        bot.answer_callback_query(call.id, f"🏷 Media tagida bot nomi: {'✅ Yoqildi' if state else '❌ Ochirildi'}")
        bot.edit_message_text(get_admin_dashboard_text(), call.message.chat.id, call.message.message_id, reply_markup=admin_main_keyboard(), parse_mode="HTML")

    elif action == "force_sync":
        threading.Thread(target=flush_sync_queue_to_supabase, daemon=True).start()
        bot.answer_callback_query(call.id, "✅ RAM ma'lumotlari Supabase'ga sinxronlandi!", show_alert=True)

    elif action == "stats":
        st = get_detailed_stats()
        alive_pct = f"{round((st['alive_priv'] / st['total_priv']) * 100, 1)}%" if st["total_priv"] > 0 else "100%"
        text = (
            f"📊 <b>Botning To'liq Real-Time Statistikasi</b>\n\n"
            f"<b>1. Auditoriya holati (Shaxsiy):</b>\n"
            f"• Jami ro'yxatdan o'tgan: <b>{st['total_priv']}</b>\n"
            f"• 🟢 Hozirda faol (tirik): <b>{st['alive_priv']}</b> ({alive_pct})\n"
            f"• 🔴 Chiqib ketgan / bloklagan: <b>{st['left_priv']}</b>\n"
            f"• 🚫 Admin bloklagan: <b>{st['banned_cnt']}</b>\n\n"
            f"<b>2. Guruhlar holati:</b>\n"
            f"• Jami guruhlar: <b>{st['total_grp']}</b>\n"
            f"• 🟢 Faol guruhlar: <b>{st['alive_grp']}</b> | 🔴 Chiqarilgan: <b>{st['left_grp']}</b>\n\n"
            f"<b>3. Yangi qo'shilganlar (O'sish):</b>\n"
            f"• Oxirgi 24 soat (Bugun): <b>+{st['joined_24h']}</b>\n"
            f"• Oxirgi 7 kun (Haftalik): <b>+{st['joined_7d']}</b>\n"
            f"• Oxirgi 30 kun (Oylik): <b>+{st['joined_30d']}</b>\n\n"
            f"<b>4. Foydalanuvchilar faolligi (Aktivlik):</b>\n"
            f"• Bugun faol bo'lganlar: <b>{st['active_24h']}</b>\n"
            f"• 7 kun ichida faollar: <b>{st['active_7d']}</b>\n"
            f"• 30 kun ichida faollar: <b>{st['active_30d']}</b>\n\n"
            f"<b>5. Tizim ko'rsatkichlari:</b>\n"
            f"• 🚀 Jami yuklash/qidiruv so'rovlari: <b>{st['total_reqs']}</b>\n"
            f"• 📌 Majburiy obuna loglari: <b>{st['total_subs']}</b>\n"
            f"• 👁 Reklama ko'rishlar: <b>{st['ad_views']}</b> | ⚡ Kesh: <b>{st['cached']}</b>\n"
            f"🕒 Vaqt: <code>{time.strftime('%Y-%m-%d %H:%M:%S')}</code>"
        )
        markup = types.InlineKeyboardMarkup()
        markup.add(
            types.InlineKeyboardButton(text="🔄 Yangilash", callback_data="adm:stats"),
            types.InlineKeyboardButton(text="📥 Excel Hisobot", callback_data="export_xl:all")
        )
        markup.add(types.InlineKeyboardButton(text="🔙 Orqaga", callback_data="adm:back"))
        try:
            bot.edit_message_text(text, call.message.chat.id, call.message.message_id, reply_markup=markup, parse_mode="HTML")
        except Exception:
            pass
        bot.answer_callback_query(call.id)

    elif action == "channels":
        ADMIN_STATE.pop(uid, None)
        channels = get_channels_ram()
        type_names = {"public": "Ommaviy", "group": "Guruh", "private": "Maxfiy", "request": "Zayavkali"}
        lines = []
        for ch in channels:
            lim_txt = f"{ch['current_count']}/{ch['target_limit']}" if ch['target_limit'] > 0 else f"{ch['current_count']}/∞"
            client_link = f"https://t.me/{bot_username}?start=stat_{ch['stat_token']}"
            lines.append(
                f"• <b>{esc(ch['title'])}</b> [{type_names.get(ch['channel_type'], ch['channel_type'])}]\n"
                f"  👁 Ko'rgan: <b>{ch['shown_count']}</b> | 👥 Obuna: <b>{lim_txt}</b>\n"
                f"  Mijoz linki: <code>{esc(client_link)}</code>"
            )
        ch_text = "\n\n".join(lines) if lines else "Hozircha kanallar yo'q."
        markup = types.InlineKeyboardMarkup(row_width=1)
        markup.add(types.InlineKeyboardButton(text="➕ Yangi kanal / guruh qo'shish", callback_data="adm:choose_ch_type"))
        for ch in channels:
            cid = ch['channel_id']
            markup.add(
                types.InlineKeyboardButton(text=f"📡 Statistika / Kim o'tdi: {ch['title']}", callback_data=f"adm_ch_logs:{cid}"),
                types.InlineKeyboardButton(text=f"🗑 O'chirish: {ch['title']} ({ch['current_count']}/{ch['target_limit'] if ch['target_limit']>0 else '∞'})", callback_data=f"adm_del_ch:{cid}")
            )
        markup.add(types.InlineKeyboardButton(text="🔙 Orqaga", callback_data="adm:back"))
        bot.edit_message_text(f"📢 <b>Majburiy Obuna Kanallari / Guruhlari:</b>\n\n{ch_text}", call.message.chat.id, call.message.message_id, reply_markup=markup, parse_mode="HTML")

    elif action == "choose_ch_type":
        markup = types.InlineKeyboardMarkup(row_width=1)
        markup.add(
            types.InlineKeyboardButton(text="📢 Ommaviy kanal (@username)", callback_data="adm_chtype:public"),
            types.InlineKeyboardButton(text="👥 Ommaviy / Maxfiy guruh", callback_data="adm_chtype:group"),
            types.InlineKeyboardButton(text="🔒 Maxfiy kanal (Oddiy link)", callback_data="adm_chtype:private"),
            types.InlineKeyboardButton(text="📩 Zayavkali maxfiy kanal (So'rov bilan)", callback_data="adm_chtype:request"),
            types.InlineKeyboardButton(text="🔙 Orqaga", callback_data="adm:channels")
        )
        bot.edit_message_text("📌 <b>Kanal yoki guruh turini tanlang:</b>", call.message.chat.id, call.message.message_id, reply_markup=markup, parse_mode="HTML")

    elif action == "ads":
        ADMIN_STATE.pop(uid, None)
        ads = get_all_ads_with_stats()
        now = time.time()
        lines = []
        for a in ads:
            status_icon = "🟢" if a["is_active"] == 1 else "🔴"
            exp_txt = f"{max(0, round((a['expires_at'] - now) / 3600, 1))}s" if a["expires_at"] > 0 else "∞"
            lim_txt = f"{a['current_views']}/{a['max_views']}" if a["max_views"] > 0 else f"{a['current_views']}/∞"
            fb_txt = " [Zaxira]" if a["is_fallback"] else ""
            client_link = f"https://t.me/{bot_username}?start=stat_{a['stat_token']}"
            lines.append(
                f"{status_icon} <b>#{a['id']}</b> [{a['ad_type']}/{a['media_type']}{fb_txt}] <b>{esc(a['text'][:45])}</b>\n"
                f"  👁 Ko'rish: <b>{lim_txt}</b> | ⏳ Vaqt: <b>{exp_txt}</b>\n"
                f"  Mijoz linki: <code>{esc(client_link)}</code>"
            )
        ad_list_txt = "\n\n".join(lines) if lines else "Hozircha reklamalar yo'q."
        markup = types.InlineKeyboardMarkup(row_width=1)
        markup.add(
            types.InlineKeyboardButton(text="➕ Kaption osti reklama (Media tagida)", callback_data="adm_add_ad:caption:0"),
            types.InlineKeyboardButton(text="➕ Qidiruv/Shazam banner", callback_data="adm_add_ad:banner:0"),
            types.InlineKeyboardButton(text="➕ Tugmali reklama (URL tugma)", callback_data="adm_add_ad:button:0"),
            types.InlineKeyboardButton(text="➕ Popup Post Reklama (Rasm/Video/GIF/Matn + Tugma)", callback_data="adm_add_popup"),
            types.InlineKeyboardButton(text="🔄 Zaxira / Rotatsiya reklama", callback_data="adm_add_ad:caption:1"),
            types.InlineKeyboardButton(text="📥 Excel Reklama Statistikasi", callback_data="export_xl:all")
        )
        for a in ads:
            markup.add(types.InlineKeyboardButton(text=f"🗑 O'chirish #{a['id']} ({a['current_views']} ko'rish)", callback_data=f"adm_del_ad:{a['id']}"))
        markup.add(types.InlineKeyboardButton(text="🔙 Orqaga", callback_data="adm:back"))
        bot.edit_message_text(f"📣 <b>Reklamalar va Statistika:</b>\n\n{ad_list_txt}", call.message.chat.id, call.message.message_id, reply_markup=markup, parse_mode="HTML")

    elif action == "admins":
        ADMIN_STATE.pop(uid, None)
        admins = get_admins()
        adm_text = "\n".join([f"• <code>{a[0]}</code> — <b>{esc(a[1])}</b>" for a in admins])
        markup = types.InlineKeyboardMarkup(row_width=1)
        if uid == SUPER_ADMIN_ID:
            markup.add(types.InlineKeyboardButton(text="➕ Yangi admin qo'shish", callback_data="adm:add_admin"))
            for a in admins:
                if a[0] != SUPER_ADMIN_ID:
                    markup.add(types.InlineKeyboardButton(text=f"🗑 O'chirish: {a[0]}", callback_data=f"adm_del_adm:{a[0]}"))
        markup.add(types.InlineKeyboardButton(text="🔙 Orqaga", callback_data="adm:back"))
        bot.edit_message_text(f"👮‍♂️ <b>Adminlar:</b>\n\n{adm_text}", call.message.chat.id, call.message.message_id, reply_markup=markup, parse_mode="HTML")

    elif action == "add_admin" and uid == SUPER_ADMIN_ID:
        ADMIN_STATE[uid] = {"step": "wait_new_admin"}
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton(text="❌ Bekor qilish", callback_data="adm:admins"))
        bot.edit_message_text("➕ Yangi adminning <b>ID</b> raqamini, <code>@username</code> ini yuboring yoki undan xabar forward qiling:", call.message.chat.id, call.message.message_id, reply_markup=markup, parse_mode="HTML")

    elif action == "broadcast":
        ADMIN_STATE[uid] = {"step": "wait_broadcast_post"}
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton(text="❌ Bekor qilish", callback_data="adm:back"))
        bot.edit_message_text(
            "📨 <b>Universal Rassilka (1-qadam):</b>\n\n"
            "Barcha faol foydalanuvchilar va guruhlarga yuboriladigan <b>istalgan postni</b> tashlang:\n"
            "<i>(Matn, Rasm, Video, GIF, Audio, Ovoz, Stiker, Dumaloq video, Fayl yoki Forward xabar)</i>",
            call.message.chat.id, call.message.message_id, reply_markup=markup, parse_mode="HTML"
        )

    elif action == "stop_broadcast":
        BROADCAST_STOP = True
        bot.answer_callback_query(call.id, "🛑 To'xtatilmoqda...")

    elif action == "ban_menu":
        ADMIN_STATE[uid] = {"step": "wait_ban_id"}
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton(text="🔙 Orqaga", callback_data="adm:back"))
        bot.edit_message_text("👤 Foydalanuvchi <b>Telegram ID</b> si yoki <code>@username</code> ini yuboring:", call.message.chat.id, call.message.message_id, reply_markup=markup, parse_mode="HTML")

    elif action == "clear_cache":
        with MEM_LOCK:
            MEM["media_cache"].clear()
            MEM["title_cache"].clear()
            MEM["sub_ttl"].clear()
            SYNC_QUEUE["media_cache"].clear()
        DIRECT_MP3_RAM.clear()
        TOP_COUNTRY_CACHE.clear()
        QUERY_RESULT_CACHE.clear()
        INLINE_RESULTS_CACHE.clear()
        exec_immediate_pg("DELETE FROM media_cache")
        bot.answer_callback_query(call.id, "⚡ Kesh tozalandi!", show_alert=True)

@bot.callback_query_handler(func=lambda call: call.data.startswith("adm_ch_logs:") and is_admin(call.from_user.id))
def adm_ch_logs_cb(call: types.CallbackQuery):
    cid = call.data.split(":", 1)[1]
    report = get_channel_live_report(cid, limit_logs=15, include_users=True) or "❌ Loglar topilmadi."
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(text="🔄 Yangilash", callback_data=f"adm_ch_logs:{cid}"))
    markup.add(types.InlineKeyboardButton(text="📥 Excel Statistika", callback_data="export_xl:all"))
    markup.add(types.InlineKeyboardButton(text="🔙 Orqaga", callback_data="adm:channels"))
    try:
        bot.edit_message_text(report, call.message.chat.id, call.message.message_id, reply_markup=markup, parse_mode="HTML")
    except Exception:
        pass
    bot.answer_callback_query(call.id)

@bot.callback_query_handler(func=lambda call: call.data.startswith("adm_add_ad:") and is_admin(call.from_user.id))
def adm_add_ad_cb(call: types.CallbackQuery):
    _, ad_type, is_fb = call.data.split(":")
    ADMIN_STATE[call.from_user.id] = {"step": "wait_ad_text", "ad_type": ad_type, "is_fallback": int(is_fb)}
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(text="❌ Bekor qilish", callback_data="adm:ads"))
    bot.edit_message_text("1️⃣ <b>Reklama matnini</b> yuboring:", call.message.chat.id, call.message.message_id, reply_markup=markup, parse_mode="HTML")

@bot.callback_query_handler(func=lambda call: call.data == "adm_add_popup" and is_admin(call.from_user.id))
def adm_add_popup_cb(call: types.CallbackQuery):
    ADMIN_STATE[call.from_user.id] = {"step": "wait_popup_media", "ad_type": "popup", "is_fallback": 0}
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(text="❌ Bekor qilish", callback_data="adm:ads"))
    bot.edit_message_text(
        "1️⃣ <b>Popup Post Reklama kontentini yuboring:</b>\n\n"
        "Rasm, Video, GIF, Audio, Ovoz, Fayl yoki oddiy Matn yuboring (tagida matni bilan):",
        call.message.chat.id, call.message.message_id, reply_markup=markup, parse_mode="HTML"
    )

@bot.callback_query_handler(func=lambda call: call.data.startswith("adm_del_ad:") and is_admin(call.from_user.id))
def adm_del_ad_cb(call: types.CallbackQuery):
    delete_ad_db(int(call.data.split(":")[1]))
    bot.answer_callback_query(call.id, "🗑 Reklama o'chirildi!")
    call.data = "adm:ads"
    admin_callbacks(call)

@bot.callback_query_handler(func=lambda call: call.data.startswith("adm_chtype:") and is_admin(call.from_user.id))
def adm_chtype_cb(call: types.CallbackQuery):
    ch_type = call.data.split(":")[1]
    ADMIN_STATE[call.from_user.id] = {"step": "wait_ch_id", "ch_type": ch_type}
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(text="❌ Bekor qilish", callback_data="adm:channels"))
    bot.edit_message_text("1️⃣ Kanal/guruh <b>ID</b> si yoki <code>@username</code> ni yuboring (yoki kanaldan post forward qiling):", call.message.chat.id, call.message.message_id, reply_markup=markup, parse_mode="HTML")

@bot.callback_query_handler(func=lambda call: call.data.startswith("adm_del_ch:") and is_admin(call.from_user.id))
def admin_del_ch_cb(call: types.CallbackQuery):
    remove_channel(call.data.split(":")[1])
    bot.answer_callback_query(call.id, "🗑 Kanal o'chirildi!")
    call.data = "adm:channels"
    admin_callbacks(call)

@bot.callback_query_handler(func=lambda call: call.data.startswith("adm_del_adm:") and call.from_user.id == SUPER_ADMIN_ID)
def admin_del_adm_cb(call: types.CallbackQuery):
    remove_admin_db(int(call.data.split(":")[1]))
    bot.answer_callback_query(call.id, "🗑 Admin o'chirildi!")
    call.data = "adm:admins"
    admin_callbacks(call)

def execute_broadcast_worker(admin_chat_id: int, from_chat_id: int, message_id: int, reply_markup=None, pin_msg: bool = False):
    global BROADCAST_STOP
    BROADCAST_STOP = False
    targets = get_all_targets()
    sent, failed = 0, 0
    stop_kb = types.InlineKeyboardMarkup()
    stop_kb.add(types.InlineKeyboardButton(text="🛑 To'xtatish", callback_data="adm:stop_broadcast"))
    status_msg = bot.send_message(admin_chat_id, f"📨 Yuborilmoqda: <b>0 / {len(targets)}</b>", reply_markup=stop_kb, parse_mode="HTML")

    for i, target_uid in enumerate(targets):
        if BROADCAST_STOP:
            break
        try:
            copied = bot.copy_message(
                chat_id=target_uid,
                from_chat_id=from_chat_id,
                message_id=message_id,
                reply_markup=reply_markup
            )
            if pin_msg:
                try:
                    bot.pin_chat_message(target_uid, copied.message_id, disable_notification=True)
                except Exception:
                    pass
            sent += 1
            time.sleep(0.035)
        except Exception as err:
            failed += 1
            err_s = str(err).lower()
            if "blocked" in err_s or "deactivated" in err_s or "kicked" in err_s or "not found" in err_s:
                mark_user_left_status(target_uid, 1)

        if (i + 1) % 50 == 0:
            try:
                bot.edit_message_text(
                    f"📨 <b>{i+1} / {len(targets)}</b> | ✅ <b>{sent}</b> | ❌ <b>{failed}</b>",
                    admin_chat_id, status_msg.message_id, reply_markup=stop_kb, parse_mode="HTML"
                )
            except Exception:
                pass

    bot.edit_message_text(
        f"✅ <b>Rassilka yakunlandi!</b>\n\n📤 Yetib bordi: <b>{sent}</b>\n🚫 Bloklagan / Chiqib ketgan: <b>{failed}</b>",
        admin_chat_id, status_msg.message_id, parse_mode="HTML"
    )

@bot.callback_query_handler(func=lambda call: call.data.startswith("bc_run:") and is_admin(call.from_user.id))
def bc_run_cb(call: types.CallbackQuery):
    uid = call.from_user.id
    st = ADMIN_STATE.pop(uid, None)
    if not st or "msg_id" not in st:
        bot.answer_callback_query(call.id, "❌ Ma'lumot eskirgan.", show_alert=True)
        return
    pin_flag = (call.data.split(":")[1] == "pin")
    bot.answer_callback_query(call.id, "🚀 Rassilka boshlandi!")
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass
    threading.Thread(
        target=execute_broadcast_worker,
        args=(call.message.chat.id, st["from_chat"], st["msg_id"], st.get("markup"), pin_flag),
        daemon=True
    ).start()

@bot.message_handler(func=lambda m: is_admin(m.from_user.id) and ADMIN_STATE.get(m.from_user.id) is not None, content_types=["text", "photo", "video", "audio", "document", "voice", "animation", "sticker", "video_note"])
def handle_admin_wizard(message: types.Message):
    uid = message.from_user.id
    st = ADMIN_STATE.get(uid, {})
    step = st.get("step")
    bot_username = get_bot_username()

    if step == "wait_ch_id":
        ch_id, ch_title = None, "Kanal/Guruh"
        if message.forward_from_chat:
            ch_id = str(message.forward_from_chat.id)
            ch_title = message.forward_from_chat.title or "Kanal"
        elif message.text:
            raw = message.text.strip()
            try:
                info = bot.get_chat(raw)
                ch_id = str(info.id)
                ch_title = info.title or ch_id
            except Exception:
                ch_id = raw
        if not ch_id:
            bot.reply_to(message, "❌ ID topilmadi. Qayta yuboring:")
            return
        st.update({"ch_id": ch_id, "ch_title": ch_title, "step": "wait_ch_link"})
        bot.reply_to(message, f"✅ <b>{esc(ch_title)}</b> (<code>{esc(ch_id)}</code>)\n\n2️⃣ <b>Havola (Invite Link yoki @username)</b> ni yuboring:", parse_mode="HTML")

    elif step == "wait_ch_link" and message.text:
        link = normalize_tg_url(message.text.strip())
        if not link.startswith("http"):
            bot.reply_to(message, "❌ <code>https://t.me/...</code> yoki <code>@username</code> ko'rinishida yuboring:", parse_mode="HTML")
            return
        st.update({"ch_url": link, "step": "wait_ch_limit"})
        bot.reply_to(message, "3️⃣ <b>Obunachi limitini</b> kiriting (masalan <code>3000</code>, cheksiz uchun <code>0</code>):", parse_mode="HTML")

    elif step == "wait_ch_limit" and message.text:
        limit = int(message.text.strip()) if message.text.strip().isdigit() else 0
        token = add_channel(st["ch_id"], st["ch_title"], st["ch_type"], st["ch_url"], limit)
        ADMIN_STATE.pop(uid, None)
        client_link = f"https://t.me/{bot_username}?start=stat_{token}"
        bot.reply_to(
            message,
            f"✅ Kanal qo'shildi! Limit: <b>{limit if limit > 0 else 'Cheksiz'}</b>\n"
            f"🔗 Mijoz uchun Real-Time statistika havolasi:\n<code>{esc(client_link)}</code>",
            reply_markup=admin_main_keyboard(),
            parse_mode="HTML"
        )

    elif step == "wait_popup_media":
        mtype, fid, txt = "text", "", ""
        if message.photo:
            mtype, fid, txt = "photo", message.photo[-1].file_id, (message.caption or "-")
        elif message.video:
            mtype, fid, txt = "video", message.video.file_id, (message.caption or "-")
        elif message.animation:
            mtype, fid, txt = "animation", message.animation.file_id, (message.caption or "-")
        elif message.document:
            mtype, fid, txt = "document", message.document.file_id, (message.caption or "-")
        elif message.audio:
            mtype, fid, txt = "audio", message.audio.file_id, (message.caption or "-")
        elif message.voice:
            mtype, fid, txt = "voice", message.voice.file_id, (message.caption or "-")
        elif message.text:
            mtype, fid, txt = "text", "", message.text.strip()
        else:
            bot.reply_to(message, "❌ Qo'llab-quvvatlanmaydigan format.")
            return
        st.update({"media_type": mtype, "media_file_id": fid, "ad_text": txt, "step": "wait_popup_buttons"})
        bot.reply_to(
            message,
            "2️⃣ <b>Tugmalarni yuboring</b> (har bir qatorga <code>Tugma nomi - https://havola</code> ko'rinishida; tugmasiz bo'lsa <code>-</code> yuboring):",
            parse_mode="HTML"
        )

    elif step == "wait_popup_buttons" and message.text:
        st.update({"ad_url": message.text.strip(), "step": "wait_ad_views"})
        bot.reply_to(message, "3️⃣ <b>Ko'rishlar limiti</b> ni kiriting (masalan <code>5000</code>, cheksiz uchun <code>0</code>):", parse_mode="HTML")

    elif step == "wait_ad_text" and message.text:
        st.update({"ad_text": message.text.strip(), "step": "wait_ad_url"})
        bot.reply_to(message, "2️⃣ <b>Havola</b> yuboring (kanal, bot yoki guruh linki; havolasiz bo'lsa <code>-</code> yuboring):", parse_mode="HTML")

    elif step == "wait_ad_url" and message.text:
        url = "" if message.text.strip() == "-" else normalize_tg_url(message.text.strip())
        st.update({"ad_url": url, "step": "wait_ad_views"})
        bot.reply_to(message, "3️⃣ <b>Ko'rishlar limiti</b> ni kiriting (masalan <code>5000</code>, cheksiz uchun <code>0</code>):", parse_mode="HTML")

    elif step == "wait_ad_views" and message.text:
        max_views = int(message.text.strip()) if message.text.strip().isdigit() else 0
        st.update({"max_views": max_views, "step": "wait_ad_hours"})
        bot.reply_to(message, "4️⃣ <b>Amal qilish muddati (soatda)</b> ni kiriting (masalan <code>24</code> yoki <code>72</code>, cheksiz uchun <code>0</code>):", parse_mode="HTML")

    elif step == "wait_ad_hours" and message.text:
        try:
            hours = float(message.text.strip())
        except ValueError:
            hours = 0.0
        token = add_ad_db(
            st["ad_type"], st["ad_text"], st["ad_url"], st["max_views"], hours,
            st.get("is_fallback", 0), st.get("media_type", "text"), st.get("media_file_id", "")
        )
        ADMIN_STATE.pop(uid, None)
        client_link = f"https://t.me/{bot_username}?start=stat_{token}"
        bot.reply_to(
            message,
            f"✅ <b>Reklama saqlandi!</b>\n\n"
            f"🔗 <b>Mijoz uchun Real-Time statistika havolasi:</b>\n<code>{esc(client_link)}</code>\n\n"
            f"<i>Ushbu havolani reklama beruvchiga yuboring — u istalgan vaqt reklama natijalarini jonli kuzata oladi.</i>",
            reply_markup=admin_main_keyboard(),
            parse_mode="HTML"
        )

    elif step == "wait_new_admin":
        new_id, new_name = None, "Admin"
        if message.forward_from:
            new_id = message.forward_from.id
            new_name = message.forward_from.first_name or "Admin"
        elif message.text:
            raw = message.text.strip()
            if raw.isdigit():
                new_id = int(raw)
            else:
                uname_clean = raw.lstrip("@").lower()
                with MEM_LOCK:
                    for u_id, u_info in MEM["users"].items():
                        if u_info.get("username") == uname_clean:
                            new_id = u_id
                            new_name = f"@{uname_clean}"
                            break
        if new_id:
            add_admin_db(new_id, new_name)
            ADMIN_STATE.pop(uid, None)
            bot.reply_to(message, f"✅ <b>{esc(new_name)}</b> (<code>{new_id}</code>) admin qilindi!", parse_mode="HTML")
        else:
            bot.reply_to(message, "❌ Foydalanuvchi topilmadi (avval botga /start bosgan bo'lishi kerak yoki ID yuboring).")

    elif step == "wait_ban_id" and message.text:
        raw = message.text.strip()
        target_id = int(raw) if raw.isdigit() else None
        if not target_id:
            uname_clean = raw.lstrip("@").lower()
            with MEM_LOCK:
                for u_id, u_info in MEM["users"].items():
                    if u_info.get("username") == uname_clean:
                        target_id = u_id
                        break
        if not target_id:
            bot.reply_to(message, "❌ Foydalanuvchi topilmadi.")
            return
        ADMIN_STATE.pop(uid, None)
        now = time.time()
        with MEM_LOCK:
            u = MEM["users"].get(target_id)
            new_status = 0 if (u and u["is_banned"] == 1) else 1
            if not u:
                u = {"chat_type": "private", "username": "", "lang": "uz", "is_banned": new_status, "is_left": 0, "joined_ts": now, "last_active": now}
                MEM["users"][target_id] = u
            else:
                u["is_banned"] = new_status
            SYNC_QUEUE["users"][target_id] = (target_id, u["chat_type"], u.get("username", ""), u["lang"], new_status, u["is_left"], u["joined_ts"], u["last_active"])
        bot.reply_to(message, f"👤 ID <code>{target_id}</code>: <b>{'🚫 Bloklandi' if new_status == 1 else '✅ Blokdan chiqarildi'}</b>", parse_mode="HTML")

    elif step == "wait_broadcast_post":
        st.update({"from_chat": message.chat.id, "msg_id": message.message_id, "step": "wait_broadcast_buttons"})
        bot.reply_to(
            message,
            "2️⃣ <b>Post ostiga URL tugmalar qo'shasizmi?</b>\n\n"
            "Har bir qatorga <code>Tugma nomi - https://havola</code> yozib yuboring.\n"
            "Agar tugma kerak bo'lmasa <code>-</code> yuboring:",
            parse_mode="HTML"
        )

    elif step == "wait_broadcast_buttons" and message.text:
        markup = parse_url_buttons_text(message.text)
        st["markup"] = markup
        st["step"] = "wait_broadcast_confirm"
        confirm_kb = types.InlineKeyboardMarkup(row_width=1)
        confirm_kb.add(
            types.InlineKeyboardButton(text="🚀 Oddiy yuborish (Hozir boshlash)", callback_data="bc_run:normal"),
            types.InlineKeyboardButton(text="📌 Yuborish + Chatda Pin (Qadab qo'yish)", callback_data="bc_run:pin"),
            types.InlineKeyboardButton(text="❌ Bekor qilish", callback_data="adm:back")
        )
        bot.reply_to(
            message,
            f"3️⃣ <b>Tayyor!</b> Jami <b>{len(get_all_targets())}</b> ta faol auditoriyaga yuborish usulini tanlang:",
            reply_markup=confirm_kb,
            parse_mode="HTML"
        )

# ==========================================
# 11. 15% -> 100% SINXRON ANIMATSIYA VA 0s MEDIA YUBORISH
# ==========================================
def safe_animate_percent(chat_id: int, msg_id: int, label: str, stop_event: threading.Event):
    pct = 15
    while not stop_event.wait(0.28):
        if pct < 90:
            pct = min(90, pct + 15)
            try:
                bot.edit_message_text(f"<b>{label} {pct}%</b>", chat_id, msg_id, parse_mode="HTML")
            except Exception:
                break

def _finish_100_and_delete(chat_id: int, msg_id: int, label: str, stop_ev: threading.Event):
    stop_ev.set()
    try:
        bot.edit_message_text(f"<b>{label} 100%</b>", chat_id, msg_id, parse_mode="HTML")
    except Exception:
        pass
    try:
        bot.delete_message(chat_id, msg_id)
    except Exception:
        pass

def _resolve_direct_hit_for_meta(full_title: str):
    futs = [
        FAST_POOL.submit(_src_hitmotop_host, "https://uz.hitmotop.com", full_title, 3),
        FAST_POOL.submit(_src_hitmotop_host, "https://rus.hitmotop.com", full_title, 3),
        FAST_POOL.submit(_src_hitmotop_host, "https://eu.hitmotop.com", full_title, 3),
        FAST_POOL.submit(_src_mp3party, full_title, 2),
        FAST_POOL.submit(_src_sefon, full_title, 2),
        FAST_POOL.submit(_src_audius, full_title, 2),
    ]
    try:
        for fut in as_completed(futs, timeout=2.2):
            res = fut.result() or []
            if res:
                return res[0]
    except Exception:
        pass
    return None

def send_audio_fast(
    chat_id: int,
    item: dict,
    user_id: int = None,
    with_video_btn: bool = False,
    reply_to_id: int = None
):
    uid = user_id or chat_id
    url = item["url"]
    full_title = item["title"]
    raw_title = item.get("raw_title") or full_title
    performer = item.get("performer") or None
    dur_sec = item.get("dur_sec") or 0
    src_type = item.get("source") or ("direct" if url.startswith("http") and "youtube" not in url else "yt")

    cache_id = f"aud:{url}"
    cap_ad = get_caption_ad_line()
    final_caption = build_media_caption(prefix_line="", ad_line=cap_ad) or None

    def attach_buttons(song_title: str, target_url: str):
        markup = types.InlineKeyboardMarkup()
        fav_key = f"fav_{uid}_{int(time.time()*1000)}_{random.randint(10,99)}"
        _lru_set(SEARCH_CACHE, fav_key, {"title": song_title, "url": target_url}, MAX_SESSION_CACHE)
        markup.add(
            types.InlineKeyboardButton(text=t(uid, "fav_add"), callback_data=f"fav_toggle:{fav_key}"),
            types.InlineKeyboardButton(text=t(uid, "share_inline_btn"), switch_inline_query=song_title[:60])
        )
        ad_btn = get_ad_button()
        if ad_btn:
            markup.add(ad_btn)
        return markup

    cached = get_cached_media(cache_id, full_title)
    if cached:
        file_id, _, title = cached
        final_title = raw_title or title
        try:
            bot.send_audio(
                chat_id,
                file_id,
                title=final_title,
                performer=performer,
                duration=int(dur_sec) if dur_sec else None,
                caption=final_caption,
                reply_markup=attach_buttons(full_title, url),
                reply_to_message_id=reply_to_id,
                parse_mode="HTML"
            )
            return
        except Exception:
            pass

    label = t(uid, "loading")
    wait_msg = bot.send_message(chat_id, f"<b>{label} 15%</b>", parse_mode="HTML")
    stop_ev = threading.Event()
    threading.Thread(
        target=safe_animate_percent,
        args=(chat_id, wait_msg.message_id, label, stop_ev),
        daemon=True
    ).start()

    # 1. Agar video havoladan MP3 ajratish yoki to'g'ridan-to'g'ri YouTube URL bo'lsa
    if src_type in ("extract_url", "yt") and url.startswith("http"):
        base_path = f"downloads/ext_{chat_id}_{int(time.time()*1000)}_{random.randint(10,99)}"
        f_cob = DL_POOL.submit(_download_via_cobalt, url, "audio")
        f_yt = DL_POOL.submit(_download_sc_or_url_sync, url, base_path, "audio")
        try:
            c_bytes, c_fname = f_cob.result(timeout=7.0)
            if c_bytes:
                bio = io.BytesIO(c_bytes)
                bio.name = safe_mp3_filename(performer or "", raw_title if raw_title != "Audio MP3" else "Audio")
                sent_msg = bot.send_audio(
                    chat_id, bio, title=raw_title, performer=performer,
                    duration=int(dur_sec) if dur_sec else None, caption=final_caption,
                    reply_markup=attach_buttons(full_title, url),
                    reply_to_message_id=reply_to_id, parse_mode="HTML", timeout=60
                )
                _finish_100_and_delete(chat_id, wait_msg.message_id, label, stop_ev)
                if sent_msg and sent_msg.audio:
                    save_cached_media(cache_id, sent_msg.audio.file_id, "audio", full_title)
                return
        except Exception:
            pass

        aud_file = None
        try:
            aud_file, title, duration = f_yt.result(timeout=85.0)
            final_t = raw_title if raw_title != "Audio MP3" else (title or "Audio MP3")
            if aud_file and os.path.exists(aud_file):
                with open(aud_file, "rb") as aud:
                    sent_msg = bot.send_audio(
                        chat_id, aud, title=final_t, performer=performer,
                        duration=int(duration or dur_sec or 0) or None,
                        caption=final_caption, reply_markup=attach_buttons(final_t, url),
                        reply_to_message_id=reply_to_id, parse_mode="HTML", timeout=90
                    )
                _finish_100_and_delete(chat_id, wait_msg.message_id, label, stop_ev)
                if sent_msg and sent_msg.audio:
                    save_cached_media(cache_id, sent_msg.audio.file_id, "audio", final_t)
                os.remove(aud_file)
                return
        except Exception:
            if aud_file and os.path.exists(aud_file):
                os.remove(aud_file)
        stop_ev.set()
        bot.edit_message_text(t(uid, "dl_audio_err"), chat_id, wait_msg.message_id, parse_mode="HTML")
        return

    # 2. Direct MP3 manbalaridan tezkor yuklash
    direct_item = item if src_type == "direct" else _resolve_direct_hit_for_meta(full_title)
    if direct_item:
        mp3_bytes = _fetch_direct_mp3_bytes(direct_item)
        if mp3_bytes:
            try:
                bio = io.BytesIO(mp3_bytes)
                bio.name = safe_mp3_filename(performer or direct_item.get("performer", ""), raw_title)
                sent_msg = bot.send_audio(
                    chat_id,
                    bio,
                    title=raw_title,
                    performer=performer or direct_item.get("performer") or None,
                    duration=int(dur_sec or direct_item.get("dur_sec") or 0) or None,
                    caption=final_caption,
                    reply_markup=attach_buttons(full_title, direct_item["url"]),
                    reply_to_message_id=reply_to_id,
                    parse_mode="HTML",
                    timeout=50
                )
                _finish_100_and_delete(chat_id, wait_msg.message_id, label, stop_ev)
                if sent_msg and sent_msg.audio:
                    save_cached_media(cache_id, sent_msg.audio.file_id, "audio", full_title)
                    save_cached_media(f"aud:{direct_item['url']}", sent_msg.audio.file_id, "audio", full_title)
                return
            except Exception:
                pass

    # 3. Zaxira YouTube + SoundCloud yuklash
    base_path = f"downloads/aud_{chat_id}_{int(time.time()*1000)}_{random.randint(10,99)}"
    aud_file = None
    search_target = url if url.startswith(("ytsearch", "scsearch")) else f"ytsearch3:{full_title}"

    try:
        aud_file, title, duration = download_file_turbo(search_target, base_path, mode="audio")
        final_title = raw_title or title or "Audio"

        if aud_file and os.path.exists(aud_file):
            with open(aud_file, "rb") as aud:
                sent_msg = bot.send_audio(
                    chat_id,
                    aud,
                    title=final_title,
                    performer=performer,
                    duration=int(duration or dur_sec or 0) or None,
                    caption=final_caption,
                    reply_markup=attach_buttons(full_title, search_target),
                    reply_to_message_id=reply_to_id,
                    parse_mode="HTML",
                    timeout=90
                )
            _finish_100_and_delete(chat_id, wait_msg.message_id, label, stop_ev)
            if sent_msg and sent_msg.audio:
                save_cached_media(cache_id, sent_msg.audio.file_id, "audio", full_title)
                save_cached_media(f"aud:{search_target}", sent_msg.audio.file_id, "audio", full_title)
            try:
                os.remove(aud_file)
            except Exception:
                pass
        else:
            stop_ev.set()
            bot.edit_message_text(t(uid, "dl_audio_err"), chat_id, wait_msg.message_id, parse_mode="HTML")
    except Exception:
        stop_ev.set()
        try:
            bot.edit_message_text(t(uid, "dl_audio_err"), chat_id, wait_msg.message_id, parse_mode="HTML")
        except Exception:
            pass
        if aud_file and os.path.exists(aud_file):
            try:
                os.remove(aud_file)
            except Exception:
                pass

def send_video_by_url(chat_id: int, url: str, user_id: int = None, reply_to_id: int = None):
    uid = user_id or chat_id
    cache_id = f"vid:{url}"
    cap_ad = get_caption_ad_line()

    cache_key = f"{chat_id}_{int(time.time()*1000)}"
    _lru_set(SEARCH_CACHE, cache_key, url, MAX_SESSION_CACHE)
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(text=t(uid, "dl_mp3_btn"), callback_data=f"extract_mp3:{cache_key}"))
    ad_btn = get_ad_button()
    if ad_btn:
        markup.add(ad_btn)

    cached = get_cached_media(cache_id)
    if cached:
        file_id, media_type, title = cached
        if media_type == "photo":
            cap = build_media_caption(f"🖼 <b>{esc(title)}</b>", cap_ad)
            bot.send_photo(chat_id, file_id, caption=cap, reply_to_message_id=reply_to_id, parse_mode="HTML")
        else:
            cap = build_media_caption(f"🎬 <b>{esc(title)}</b>", cap_ad)
            bot.send_video(chat_id, file_id, caption=cap, reply_to_message_id=reply_to_id, reply_markup=markup, parse_mode="HTML")
        return

    label = t(uid, "loading")
    wait_msg = bot.send_message(chat_id, f"<b>{label} 15%</b>", reply_to_message_id=reply_to_id, parse_mode="HTML")
    stop_ev = threading.Event()
    threading.Thread(target=safe_animate_percent, args=(chat_id, wait_msg.message_id, label, stop_ev), daemon=True).start()

    base_path = f"downloads/vid_{chat_id}_{int(time.time()*1000)}"

    f_cob = DL_POOL.submit(_download_via_cobalt, url, "video")
    f_yt = DL_POOL.submit(_download_sc_or_url_sync, url, base_path, "video")

    try:
        c_bytes, c_fname = f_cob.result(timeout=7.0)
        if c_bytes:
            bio = io.BytesIO(c_bytes)
            bio.name = c_fname
            cap = build_media_caption("🎬 <b>Media</b>", cap_ad)
            sent_msg = bot.send_video(chat_id, bio, caption=cap, reply_to_message_id=reply_to_id, reply_markup=markup, parse_mode="HTML", timeout=90)
            _finish_100_and_delete(chat_id, wait_msg.message_id, label, stop_ev)
            if sent_msg and sent_msg.video:
                save_cached_media(cache_id, sent_msg.video.file_id, "video", "Media")
            return
    except Exception:
        pass

    downloaded_file = None
    try:
        downloaded_file, title, _ = f_yt.result(timeout=85.0)
        if downloaded_file and os.path.exists(downloaded_file):
            ext = os.path.splitext(downloaded_file)[1].lower()
            with open(downloaded_file, "rb") as f:
                if ext in [".jpg", ".jpeg", ".png", ".webp"]:
                    cap = build_media_caption(f"🖼 <b>{esc(title)}</b>", cap_ad)
                    sent_msg = bot.send_photo(chat_id, f, caption=cap, reply_to_message_id=reply_to_id, parse_mode="HTML", timeout=90)
                    _finish_100_and_delete(chat_id, wait_msg.message_id, label, stop_ev)
                    save_cached_media(cache_id, sent_msg.photo[-1].file_id, "photo", title)
                else:
                    cap = build_media_caption(f"🎬 <b>{esc(title)}</b>", cap_ad)
                    sent_msg = bot.send_video(chat_id, f, caption=cap, reply_to_message_id=reply_to_id, reply_markup=markup, parse_mode="HTML", timeout=90)
                    _finish_100_and_delete(chat_id, wait_msg.message_id, label, stop_ev)
                    save_cached_media(cache_id, sent_msg.video.file_id, "video", title)
            os.remove(downloaded_file)
        else:
            stop_ev.set()
            bot.edit_message_text(t(uid, "dl_video_err"), chat_id, wait_msg.message_id, parse_mode="HTML")
    except Exception:
        stop_ev.set()
        try:
            bot.edit_message_text(t(uid, "dl_video_err"), chat_id, wait_msg.message_id, parse_mode="HTML")
        except Exception:
            pass
        if downloaded_file and os.path.exists(downloaded_file):
            os.remove(downloaded_file)

@bot.message_handler(func=lambda m: bool(m.text and re.search(r'(https?://|www\.|youtu\.be/|youtube\.com/|instagram\.com/|tiktok\.com/|vm\.tiktok\.com/|vt\.tiktok\.com/|facebook\.com/|fb\.watch/|pin\.it/|pinterest\.com/|threads\.net/|t\.me/|snapchat\.com/|likee\.video/)', m.text, re.I)))
def handle_url(message: types.Message):
    if not gate_user(message):
        return
    m_url = re.search(r'(https?://[^\s]+|(?:www\.|youtu\.be/|youtube\.com/|instagram\.com/|tiktok\.com/|vm\.tiktok\.com/|vt\.tiktok\.com/|facebook\.com/|fb\.watch/|pin\.it/|pinterest\.com/|threads\.net/|t\.me/|snapchat\.com/|likee\.video/)[^\s]+)', message.text, re.I)
    if m_url:
        raw_u = m_url.group(0).strip()
        if not raw_u.lower().startswith("http"):
            raw_u = "https://" + raw_u
        send_video_by_url(message.chat.id, raw_u, user_id=message.from_user.id, reply_to_id=message.message_id)

@bot.callback_query_handler(func=lambda call: call.data.startswith("extract_mp3:"))
def extract_mp3_cb(call: types.CallbackQuery):
    uid = call.from_user.id
    if call.message.chat.type == "private":
        not_sub = check_subscription_fast(call.from_user)
        if not_sub:
            bot.answer_callback_query(call.id, t(uid, "sub_not_yet"), show_alert=True)
            return
    cache_key = call.data.split(":", 1)[1]
    url = SEARCH_CACHE.get(cache_key)
    if not url:
        bot.answer_callback_query(call.id, t(uid, "expired"), show_alert=True)
        return
    bot.answer_callback_query(call.id, "🎵")
    send_audio_fast(
        call.message.chat.id,
        {"url": url, "title": "Audio MP3", "raw_title": "Audio MP3", "performer": "", "dur_sec": 0, "source": "extract_url"},
        user_id=uid,
        with_video_btn=False
    )

# ==========================================
# 12. SHAZAM, QIDIRUV, TOP VA SEVIMLILAR
# ==========================================
async def recognize_audio(file_path: str):
    shazam = Shazam()
    return await shazam.recognize(file_path)

@bot.message_handler(content_types=["voice", "audio", "video", "video_note"])
def handle_shazam(message: types.Message):
    if not gate_user(message):
        return
    uid = message.from_user.id

    wait_m = bot.reply_to(message, t(uid, "shazam_wait"), parse_mode="HTML")
    file_id = (
        message.voice.file_id if message.voice else
        message.audio.file_id if message.audio else
        message.video.file_id if message.video else
        message.video_note.file_id
    )
    temp_file = f"downloads/shazam_{uid}_{message.message_id}.ogg"

    try:
        file_info = bot.get_file(file_id)
        downloaded = bot.download_file(file_info.file_path)
        with open(temp_file, "wb") as f:
            f.write(downloaded)

        out = asyncio.run(recognize_audio(temp_file))
        track = out.get('track')

        if track:
            title = track.get('title', "Noma'lum")
            subtitle = track.get('subtitle', 'Ijrochi')
            full_track_name = f"{subtitle} - {title}"

            try:
                bot.edit_message_text(
                    t(uid, "shazam_found", artist=esc(subtitle), title=esc(title)),
                    message.chat.id, wait_m.message_id, parse_mode="HTML"
                )
            except Exception:
                pass

            hits = search_music(full_track_name)
            chosen = hits[0] if hits else {
                "url": f"ytsearch3:{full_track_name}",
                "title": full_track_name,
                "raw_title": title,
                "performer": subtitle,
                "dur_sec": 0,
                "source": "meta"
            }
            send_audio_fast(message.chat.id, chosen, user_id=uid, with_video_btn=False, reply_to_id=message.message_id)
            try:
                bot.delete_message(message.chat.id, wait_m.message_id)
            except Exception:
                pass
        else:
            bot.edit_message_text(t(uid, "shazam_not_found"), message.chat.id, wait_m.message_id, parse_mode="HTML")
    except Exception:
        try:
            bot.edit_message_text(t(uid, "shazam_not_found"), message.chat.id, wait_m.message_id, parse_mode="HTML")
        except Exception:
            pass
    finally:
        if os.path.exists(temp_file):
            os.remove(temp_file)

def build_search_page(user_id: int, page: int = 0):
    data = SEARCH_CACHE.get(f"srch_{user_id}")
    if not data:
        return None, None
    query = data['query']
    entries = data['entries']
    mode = data.get('mode', 'search')
    active_country = data.get('country', 'uz')

    total_pages = max(1, (len(entries) + 9) // 10)
    page = max(0, min(page, total_pages - 1))
    start = page * 10
    chunk = entries[start:start + 10]

    lines = []
    for i, e in enumerate(chunk):
        dur_badge = f" <code>[{e['duration']}]</code>" if e.get("duration") else ""
        lines.append(f"<b>{start + i + 1}. {esc(e['title'])}</b>{dur_badge}")

    banner = get_banner_ad_line()
    header_prefix = "" if mode == "top" else "🔎 "
    text = f"{header_prefix}<b>{esc(query)}</b>\n\n" + "\n".join(lines) + banner

    markup = types.InlineKeyboardMarkup(row_width=5)

    if mode == "top":
        flag_btns = []
        for c in TOP_COUNTRIES:
            lbl = f"• {c['flag']} •" if c["code"] == active_country else c["flag"]
            flag_btns.append(types.InlineKeyboardButton(text=lbl, callback_data=f"top_cnt:{c['code']}"))
        markup.add(*flag_btns)

    btns = [types.InlineKeyboardButton(text=str(i + 1), callback_data=f"pick:{page}:{i}") for i in range(len(chunk))]
    markup.add(*btns)

    if total_pages > 1:
        next_page = (page + 1) if (page + 1) < total_pages else 0
        prev_page = (page - 1) if page > 0 else (total_pages - 1)
        markup.add(
            types.InlineKeyboardButton(text="⬅️", callback_data=f"srch_page:{prev_page}"),
            types.InlineKeyboardButton(text="❌", callback_data="close_msg"),
            types.InlineKeyboardButton(text="➡️", callback_data=f"srch_page:{next_page}")
        )
    else:
        markup.add(types.InlineKeyboardButton(text="❌", callback_data="close_msg"))

    ad_btn = get_ad_button()
    if ad_btn:
        markup.add(ad_btn)
    return text, markup

@bot.message_handler(func=lambda m: m.text and not m.text.startswith("/"))
def handle_text_search(message: types.Message):
    if message.chat.type != "private":
        return
    if not gate_user(message):
        return
    uid = message.from_user.id

    query = message.text.strip()
    try:
        entries = search_music(query)
        if not entries:
            bot.reply_to(message, t(uid, "search_not_found"), parse_mode="HTML")
            return

        _lru_set(SEARCH_CACHE, f"srch_{uid}", {'query': query, 'entries': entries, 'mode': 'search'}, MAX_SESSION_CACHE)
        text, markup = build_search_page(uid, page=0)
        bot.reply_to(message, text, reply_markup=markup, parse_mode="HTML")
        prefetch_top_results(entries)
    except Exception:
        bot.reply_to(message, t(uid, "search_err"), parse_mode="HTML")

@bot.callback_query_handler(func=lambda call: call.data.startswith("srch_page:"))
def srch_page_cb(call: types.CallbackQuery):
    uid = call.from_user.id
    if call.message.chat.type == "private":
        not_sub = check_subscription_fast(call.from_user)
        if not_sub:
            bot.answer_callback_query(call.id, t(uid, "sub_not_yet"), show_alert=True)
            return
    page = int(call.data.split(":")[1])
    text, markup = build_search_page(uid, page=page)
    if text:
        try:
            bot.edit_message_text(text, call.message.chat.id, call.message.message_id, reply_markup=markup, parse_mode="HTML")
        except Exception:
            pass
    bot.answer_callback_query(call.id)

@bot.callback_query_handler(func=lambda call: call.data == "close_msg")
def close_msg_cb(call: types.CallbackQuery):
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass

@bot.callback_query_handler(func=lambda call: call.data.startswith("pick:"))
def pick_music_cb(call: types.CallbackQuery):
    uid = call.from_user.id
    if call.message.chat.type == "private":
        not_sub = check_subscription_fast(call.from_user)
        if not_sub:
            bot.answer_callback_query(call.id, t(uid, "sub_not_yet"), show_alert=True)
            return

    parts = call.data.split(":")
    page, idx = int(parts[1]), int(parts[2])
    data = SEARCH_CACHE.get(f"srch_{uid}")
    if not data:
        bot.answer_callback_query(call.id, t(uid, "expired"), show_alert=True)
        return

    real_idx = page * 10 + idx
    entries = data['entries']
    if real_idx >= len(entries):
        return

    chosen = entries[real_idx]
    bot.answer_callback_query(call.id, "🎵")
    send_audio_fast(call.message.chat.id, chosen, user_id=uid, with_video_btn=False)

# ==========================================
# 13. INLINE MODE (0.0s TO'G'RIDAN-TO'G'RI MP3 + ZAXIRA YUKLASH)
# ==========================================
@bot.inline_handler(func=lambda query: True)
def inline_music_search(inline_query: types.InlineQuery):
    uid = inline_query.from_user.id
    register_chat(uid, "private", getattr(inline_query.from_user, "username", ""))
    if is_user_banned(uid):
        return

    q = (inline_query.query or "").strip()
    bot_username = get_bot_username()
    cap_ad = get_caption_ad_line()
    final_caption = build_media_caption(prefix_line="", ad_line=cap_ad) or f"📥 @{esc(bot_username)}"

    entries = get_country_top_songs("uz")[:10] if not q else search_music(q)[:10]

    results = []
    for item in entries:
        url = item["url"]
        title = item["title"]
        raw_title = item.get("raw_title") or title
        performer = item.get("performer") or ""
        dur_sec = int(item.get("dur_sec") or 0)
        dur = f" [{item['duration']}]" if item.get("duration") else ""
        cached = get_cached_media(f"aud:{url}", title)

        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton(text=f"🔎 @{bot_username}", switch_inline_query=" "))
        ad_btn = get_ad_button()
        if ad_btn:
            markup.add(ad_btn)

        if cached:
            file_id, _, _ = cached
            results.append(
                types.InlineQueryResultCachedAudio(
                    id=f"c_{secrets.token_hex(6)}",
                    audio_file_id=file_id,
                    caption=final_caption,
                    parse_mode="HTML",
                    reply_markup=markup
                )
            )
        elif item.get("source") == "direct" and url.startswith("http"):
            results.append(
                types.InlineQueryResultAudio(
                    id=f"d_{secrets.token_hex(6)}",
                    audio_url=url,
                    title=raw_title[:80],
                    performer=performer[:60] if performer else None,
                    audio_duration=dur_sec if dur_sec > 0 else None,
                    caption=final_caption,
                    parse_mode="HTML",
                    reply_markup=markup
                )
            )
        else:
            token = f"inl_{secrets.token_hex(6)}"
            _lru_set(INLINE_RESULTS_CACHE, token, item, MAX_SESSION_CACHE)
            msg_content = types.InputTextMessageContent(
                message_text=f"🎵 <b>{esc(title)}</b>\n⏳ <i>Yuklanmoqda...</i>",
                parse_mode="HTML"
            )
            results.append(
                types.InlineQueryResultArticle(
                    id=token,
                    title=f"🎵 {title}",
                    description=f"Bosilganda MP3 yuboriladi{dur}",
                    input_message_content=msg_content,
                    reply_markup=markup
                )
            )

    try:
        bot.answer_inline_query(
            inline_query.id,
            results,
            cache_time=15,
            is_personal=True,
            switch_pm_text="🎙 Ovoz orqali qidirish (Shazam)",
            switch_pm_parameter="shazam"
        )
    except Exception:
        pass

def _get_inline_upload_target_chat(user_id: int) -> int:
    if SUPER_ADMIN_ID:
        return SUPER_ADMIN_ID
    with MEM_LOCK:
        for aid in MEM["admins"].keys():
            if aid:
                return aid
    return user_id

@bot.chosen_inline_handler(func=lambda chosen: chosen.result_id.startswith("inl_"))
def chosen_inline_audio_loader(chosen: types.ChosenInlineResult):
    token = chosen.result_id
    inline_msg_id = chosen.inline_message_id
    item = INLINE_RESULTS_CACHE.get(token)
    if not item or not inline_msg_id:
        return

    url = item["url"]
    title = item["title"]
    raw_title = item.get("raw_title") or title
    performer = item.get("performer") or None
    dur_sec = item.get("dur_sec") or 0
    bot_username = get_bot_username()
    cap_ad = get_caption_ad_line()
    final_caption = build_media_caption(prefix_line="", ad_line=cap_ad) or f"📥 @{esc(bot_username)}"
    target_chat = _get_inline_upload_target_chat(chosen.from_user.id)

    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(text=f"🔎 @{bot_username}", switch_inline_query=" "))
    ad_btn = get_ad_button()
    if ad_btn:
        markup.add(ad_btn)

    cached = get_cached_media(f"aud:{url}", title)
    if cached:
        file_id, _, _ = cached
        try:
            media = types.InputMediaAudio(media=file_id, caption=final_caption, parse_mode="HTML", title=raw_title, performer=performer)
            bot.edit_message_media(media=media, inline_message_id=inline_msg_id, reply_markup=markup)
            return
        except Exception:
            pass

    direct_item = item if item.get("source") == "direct" else _resolve_direct_hit_for_meta(title)
    if direct_item:
        mp3_bytes = _fetch_direct_mp3_bytes(direct_item)
        if mp3_bytes and target_chat:
            try:
                bio = io.BytesIO(mp3_bytes)
                bio.name = safe_mp3_filename(performer or "", raw_title)
                sent_msg = bot.send_audio(target_chat, bio, title=raw_title, performer=performer, duration=int(dur_sec) if dur_sec else None, disable_notification=True)
                file_id = sent_msg.audio.file_id
                save_cached_media(f"aud:{url}", file_id, "audio", title)
                try:
                    bot.delete_message(target_chat, sent_msg.message_id)
                except Exception:
                    pass
                media = types.InputMediaAudio(media=file_id, caption=final_caption, parse_mode="HTML", title=raw_title, performer=performer)
                bot.edit_message_media(media=media, inline_message_id=inline_msg_id, reply_markup=markup)
                return
            except Exception:
                pass

    base_path = f"downloads/inl_{int(time.time()*1000)}_{random.randint(100,999)}"
    search_target = url if url.startswith(("ytsearch", "scsearch")) else f"ytsearch3:{title}"
    aud_file = None
    try:
        aud_file, dl_title, duration = download_file_turbo(search_target, base_path, mode="audio")
        final_title = raw_title or dl_title
        if aud_file and os.path.exists(aud_file) and target_chat:
            with open(aud_file, "rb") as aud:
                sent_msg = bot.send_audio(target_chat, aud, title=final_title, duration=int(duration) if duration else None, disable_notification=True)
            file_id = sent_msg.audio.file_id
            save_cached_media(f"aud:{url}", file_id, "audio", title)
            try:
                bot.delete_message(target_chat, sent_msg.message_id)
            except Exception:
                pass
            media = types.InputMediaAudio(media=file_id, caption=final_caption, parse_mode="HTML", title=final_title)
            bot.edit_message_media(media=media, inline_message_id=inline_msg_id, reply_markup=markup)
            os.remove(aud_file)
        else:
            bot.edit_message_text("❌ <b>Musiqani yuklab bo'lmadi.</b>", inline_message_id=inline_msg_id, parse_mode="HTML")
    except Exception:
        try:
            bot.edit_message_text("❌ <b>Musiqani yuklab bo'lmadi.</b>", inline_message_id=inline_msg_id, parse_mode="HTML")
        except Exception:
            pass
        if aud_file and os.path.exists(aud_file):
            os.remove(aud_file)

# ==========================================
# 14. RENDER HEALTH-CHECK SERVER VA ISHGA TUSHIRISH
# ==========================================
class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK - Tarona Bot 1M+ Scale Active")

    def log_message(self, format, *args):
        return

def start_render_web_server():
    server = HTTPServer(("0.0.0.0", PORT), HealthCheckHandler)
    print(f"🌐 Render Health-Check Web Server {PORT}-portda ishga tushdi.")
    server.serve_forever()

def get_commands_for_lang(lang: str):
    if lang == "ru":
        return [
            types.BotCommand("start", "🚀 Запустить бота | Start"),
            types.BotCommand("top", "🔥 Популярные песни | ТОП"),
            types.BotCommand("fav", "❤️ Избранная музыка | Favorites"),
            types.BotCommand("lang", "🌐 Сменить язык | Til / Language")
        ]
    elif lang == "en":
        return [
            types.BotCommand("start", "🚀 Start the bot | Boshlash"),
            types.BotCommand("top", "🔥 Trending songs | TOP"),
            types.BotCommand("fav", "❤️ Favorite songs | Sevimlilar"),
            types.BotCommand("lang", "🌐 Change language | Til / Язык")
        ]
    return [
        types.BotCommand("start", "🚀 Botni ishga tushirish | Start"),
        types.BotCommand("top", "🔥 Eng mashhur qo'shiqlar | TOP"),
        types.BotCommand("fav", "❤️ Sevimli musiqalarim | Favorites"),
        types.BotCommand("lang", "🌐 Tilni o'zgartirish | Язык / Language")
    ]

def setup_user_commands(user_id: int, lang: str):
    try:
        bot.set_my_commands(get_commands_for_lang(lang), scope=types.BotCommandScopeChat(chat_id=user_id))
    except Exception:
        pass

def setup_bot_commands():
    try:
        bot.set_my_commands(get_commands_for_lang("uz"))
    except Exception:
        pass

if __name__ == "__main__":
    init_and_load_supabase()
    threading.Thread(target=start_render_web_server, daemon=True).start()
    threading.Thread(target=background_supabase_sync_worker, daemon=True).start()
    threading.Thread(target=cleanup_old_downloads_worker, daemon=True).start()
    print("🚀 Tarona Bot | 0.000s RAM + Supabase + Inline Direct Audio + YouTube Turbo ishga tushdi...")
    while True:
        try:
            setup_bot_commands()
            bot.infinity_polling(
                timeout=30,
                long_polling_timeout=25,
                skip_pending=True,
                allowed_updates=telebot.util.update_types
            )
        except Exception as err:
            print(f"Qayta ulanilmoqda ({err})...")
            time.sleep(3)
