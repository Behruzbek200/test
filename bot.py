# -*- coding: utf-8 -*-
"""
TARONA BOT v3.3 — 9 ta MP3 bazasi + O'zbekcha aqlli imlo + 1.5s qidiruv + 0.1s kesh yuklash.
"""
import os
import re
import io
import csv
import gc
import html
import json
import time
import glob
import hmac
import base64
import hashlib
import random
import shutil
import asyncio
import secrets
import threading
import subprocess
from collections import OrderedDict, deque
from difflib import SequenceMatcher
from urllib.parse import quote, quote_plus, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FutTimeout

import httpx
try:
    from curl_cffi import requests as cffi_requests
    HAS_CFFI = True
except Exception:
    cffi_requests = None
    HAS_CFFI = False

from bs4 import BeautifulSoup
import telebot
from telebot import types, apihelper
import yt_dlp
import imageio_ffmpeg
from shazamio import Shazam
import psycopg2
from psycopg2 import pool

try:
    import resource
except Exception:
    resource = None

# ==========================================
# 0. LOG
# ==========================================
ERRLOG = deque(maxlen=60)


def log(msg: str):
    line = f"{time.strftime('%H:%M:%S')} {msg}"[:300]
    ERRLOG.append(line)
    print(line, flush=True)


# ==========================================
# 1. SOZLAMALAR
# ==========================================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
SUPER_ADMIN_ID = int(os.environ.get("SUPER_ADMIN_ID", "0").strip() or 0)
PORT = int(os.environ.get("PORT", "10000"))

PROXY_URL = (os.environ.get("PROXY_URL") or os.environ.get("DEFAULT_PROXY") or "").strip() or None
PROXY_UZ = os.environ.get("PROXY_UZ", "").strip() or PROXY_URL
PROXY_US = os.environ.get("PROXY_US", "").strip() or PROXY_URL
PROXY_EU = os.environ.get("PROXY_EU", "").strip() or PROXY_URL
PROXY_ALL = os.environ.get("PROXY_ALL", "0") == "1"

PUBLIC_URL = (os.environ.get("PUBLIC_URL") or os.environ.get("WEBHOOK_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")
COBALT_API_URL = os.environ.get("COBALT_API_URL", "").strip()
COBALT_API_KEY = os.environ.get("COBALT_API_KEY", "").strip()
YT_CLIENTS = [c.strip() for c in os.environ.get("YT_CLIENTS", "").split(",") if c.strip()]
PIPED_LIST = [p.strip().rstrip("/") for p in os.environ.get(
    "PIPED_INSTANCES",
    "https://pipedapi.kavin.rocks,https://pipedapi.adminforge.de,https://api.piped.private.coffee"
).split(",") if p.strip()]
FILE_CACHE_MAX = int(os.environ.get("FILE_CACHE_MB", "150")) * 1024 * 1024
MAX_TG_BYTES = 49 * 1024 * 1024

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN muhit o'zgaruvchisi kiritilmagan!")

apihelper.CONNECT_TIMEOUT = 15
apihelper.READ_TIMEOUT = 90
apihelper.WRITE_TIMEOUT = 90
try:
    apihelper.RETRY_ON_ERROR = True
except Exception:
    pass

os.makedirs("downloads/pre", exist_ok=True)
FFMPEG_BIN = imageio_ffmpeg.get_ffmpeg_exe()

try:
    os.makedirs("/tmp/bin", exist_ok=True)
    _lnk = "/tmp/bin/ffmpeg"
    if not os.path.exists(_lnk):
        os.symlink(FFMPEG_BIN, _lnk)
    os.environ["PATH"] = "/tmp/bin" + os.pathsep + os.environ.get("PATH", "")
except Exception:
    pass

COOKIE_SRC = None
_ck = os.environ.get("COOKIES_TXT", "").strip()
if _ck:
    try:
        if "\\n" in _ck and "\n" not in _ck:
            _ck = _ck.replace("\\n", "\n")
        COOKIE_SRC = "/tmp/cookies_src.txt"
        with open(COOKIE_SRC, "w", encoding="utf-8") as _f:
            _f.write(_ck + "\n")
    except Exception:
        COOKIE_SRC = None


class BotExc(telebot.ExceptionHandler):
    def handle(self, exception):
        log(f"BOT xato: {exception!r}")
        return True


bot = telebot.TeleBot(BOT_TOKEN, threaded=True, num_threads=45, exception_handler=BotExc())

UZ_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "uz-UZ,uz;q=0.9,ru-RU;q=0.8,en-US;q=0.7"
}
CFFI_PROFILES = ("chrome124", "chrome120", "chrome116", "safari17_0")

HTTP = httpx.Client(
    http2=False,
    proxy=PROXY_URL if PROXY_ALL else None,
    timeout=httpx.Timeout(8.0, connect=3.0),
    limits=httpx.Limits(max_connections=150, max_keepalive_connections=80, keepalive_expiry=60.0),
    follow_redirects=True,
    headers=UZ_HEADERS
)


def get_proxy_for_url(target: str):
    tl = (target or "").lower()
    if any(x in tl for x in ("hitmotop", "sefon", "mp3party", "zaycev", "drivemusic", "muzmo", "vmuzike")):
        return PROXY_UZ
    if any(x in tl for x in ("youtube", "youtu.be", "instagram", "tiktok", "facebook", "fb.watch", "threads", "snapchat", "pinterest", "pin.it", "likee")):
        pool_px = [p for p in (PROXY_US, PROXY_EU) if p]
        return random.choice(pool_px) if pool_px else None
    return PROXY_URL if PROXY_ALL else None


def smart_get(url: str, params=None, headers=None, timeout: float = 2.6):
    px = get_proxy_for_url(url)
    hdrs = dict(UZ_HEADERS)
    if headers:
        hdrs.update(headers)
    if HAS_CFFI and cffi_requests:
        proxies = {"http": px, "https": px} if px else None
        for prof in (random.choice(CFFI_PROFILES), "chrome120"):
            try:
                r = cffi_requests.get(
                    url, params=params, headers=hdrs, proxies=proxies,
                    impersonate=prof, timeout=timeout, allow_redirects=True
                )
                if r.status_code == 200:
                    return r
            except Exception:
                continue
    try:
        if px and not PROXY_ALL:
            with httpx.Client(proxy=px, timeout=timeout, follow_redirects=True, headers=hdrs) as cl:
                return cl.get(url, params=params)
        return HTTP.get(url, params=params, headers=hdrs, timeout=timeout)
    except Exception:
        return None


def smart_post(url: str, data=None, json_body=None, headers=None, timeout: float = 7.0):
    px = get_proxy_for_url(url)
    hdrs = dict(UZ_HEADERS)
    if headers:
        hdrs.update(headers)
    if HAS_CFFI and cffi_requests:
        try:
            proxies = {"http": px, "https": px} if px else None
            r = cffi_requests.post(
                url, data=data, json=json_body, headers=hdrs, proxies=proxies,
                impersonate="chrome124", timeout=timeout, allow_redirects=True
            )
            if r.status_code == 200:
                return r
        except Exception:
            pass
    try:
        if px and not PROXY_ALL:
            with httpx.Client(proxy=px, timeout=timeout, follow_redirects=True, headers=hdrs) as cl:
                return cl.post(url, data=data, json=json_body)
        return HTTP.post(url, data=data, json=json_body, headers=hdrs, timeout=timeout)
    except Exception:
        return None


FAST_POOL = ThreadPoolExecutor(max_workers=65)
STAGE_POOL = ThreadPoolExecutor(max_workers=35)
DL_POOL = ThreadPoolExecutor(max_workers=25)
JOB_POOL = ThreadPoolExecutor(max_workers=35)
YT_SEM = threading.Semaphore(3)
HTTP_DL_SEM = threading.Semaphore(14)

MAX_MEDIA_CACHE = 60_000
MAX_SESSION_CACHE = 20_000
QUERY_CACHE_TTL = 3600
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
    clean = re.sub(r'[\\/*?:"<>|\n\r]+', "", base).strip() or "audio"
    return f"{clean[:95]}.mp3"


def generate_stat_token(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(6)}"


def safe_remove(path):
    try:
        if path and os.path.isfile(path):
            os.remove(path)
    except Exception:
        pass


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
# 2. KO'P TILLI MATNLAR & TOP DAVLATLAR
# ==========================================
TOP_COUNTRIES = [
    {"code": "uz", "flag": "🇺🇿", "name_uz": "O'zbekiston TOP", "name_ru": "ТОП Узбекистан", "name_en": "Uzbekistan TOP", "queries": ["uzbek hit 2026", "jaloliddin ahmadaliyev", "hamdam sobirov", "ozoda nursaidova", "shohruhxon"]},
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
            "Qo'shiq nomi, ijrochi yoki qo'shiq matnidan so'zlar yozing — 10 tadan 30 tagacha aniq MP3 topib beraman.\n\n"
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
        "dl_video_err": "❌ <b>Havolani yuklab bo'lmadi.</b> Profil yopiq, fayl katta (50MB+) yoki havola noto'g'ri.",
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
            "⚡ /top — World TOP & 5 countries | ❤️ /fav — Favorites | 🌐 /lang — Language"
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
# 3. SUPABASE POSTGRESQL + RAM SINXRONIZATSIYA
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
        DB_POOL = psycopg2.pool.ThreadedConnectionPool(1, 8, dsn=url, connect_timeout=10)
        return DB_POOL
    except Exception as e:
        log(f"DB Pool ulanish xatosi: {e}")
        return None


def get_pg_conn():
    if DB_POOL:
        try:
            return DB_POOL.getconn()
        except Exception:
            pass
    if DATABASE_URL:
        try:
            return psycopg2.connect(DATABASE_URL, connect_timeout=10)
        except Exception as e:
            log(f"DB connect: {e}")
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
        except Exception as e:
            log(f"DB exec: {e}")
            try:
                conn.rollback()
            except Exception:
                pass
        finally:
            put_pg_conn(conn)
    FAST_POOL.submit(_bg)


def init_and_load_supabase():
    init_db_pool()
    conn = get_pg_conn()
    if not conn:
        log("⚠️ DATABASE_URL yo'q yoki ulanmadi — faqat RAM rejimida ishlayapti.")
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
            col_migrations = [
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS chat_type TEXT DEFAULT 'private'",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS username TEXT DEFAULT ''",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS lang TEXT DEFAULT 'uz'",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS is_banned INT DEFAULT 0",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS is_left INT DEFAULT 0",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS joined_ts DOUBLE PRECISION DEFAULT 0",
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS last_active DOUBLE PRECISION DEFAULT 0",
                "ALTER TABLE channels ADD COLUMN IF NOT EXISTS title TEXT DEFAULT 'Kanal'",
                "ALTER TABLE channels ADD COLUMN IF NOT EXISTS channel_type TEXT DEFAULT 'public'",
                "ALTER TABLE channels ADD COLUMN IF NOT EXISTS invite_link TEXT DEFAULT ''",
                "ALTER TABLE channels ADD COLUMN IF NOT EXISTS target_limit INT DEFAULT 0",
                "ALTER TABLE channels ADD COLUMN IF NOT EXISTS current_count INT DEFAULT 0",
                "ALTER TABLE channels ADD COLUMN IF NOT EXISTS shown_count INT DEFAULT 0",
                "ALTER TABLE channels ADD COLUMN IF NOT EXISTS stat_token TEXT DEFAULT ''",
                "ALTER TABLE ads ADD COLUMN IF NOT EXISTS ad_type TEXT DEFAULT 'caption'",
                "ALTER TABLE ads ADD COLUMN IF NOT EXISTS text TEXT DEFAULT ''",
                "ALTER TABLE ads ADD COLUMN IF NOT EXISTS url TEXT DEFAULT ''",
                "ALTER TABLE ads ADD COLUMN IF NOT EXISTS media_type TEXT DEFAULT 'text'",
                "ALTER TABLE ads ADD COLUMN IF NOT EXISTS media_file_id TEXT DEFAULT ''",
                "ALTER TABLE ads ADD COLUMN IF NOT EXISTS max_views INT DEFAULT 0",
                "ALTER TABLE ads ADD COLUMN IF NOT EXISTS current_views INT DEFAULT 0",
                "ALTER TABLE ads ADD COLUMN IF NOT EXISTS clicks INT DEFAULT 0",
                "ALTER TABLE ads ADD COLUMN IF NOT EXISTS expires_at DOUBLE PRECISION DEFAULT 0",
                "ALTER TABLE ads ADD COLUMN IF NOT EXISTS is_fallback INT DEFAULT 0",
                "ALTER TABLE ads ADD COLUMN IF NOT EXISTS is_active INT DEFAULT 1",
                "ALTER TABLE ads ADD COLUMN IF NOT EXISTS stat_token TEXT DEFAULT ''",
                "ALTER TABLE admins ADD COLUMN IF NOT EXISTS name TEXT DEFAULT 'Admin'",
                "ALTER TABLE favorites ADD COLUMN IF NOT EXISTS url TEXT DEFAULT ''",
                "ALTER TABLE favorites ADD COLUMN IF NOT EXISTS title TEXT DEFAULT ''",
                "ALTER TABLE favorites ADD COLUMN IF NOT EXISTS created_ts DOUBLE PRECISION DEFAULT 0",
                "ALTER TABLE media_cache ADD COLUMN IF NOT EXISTS cache_id TEXT",
                "ALTER TABLE media_cache ADD COLUMN IF NOT EXISTS file_id TEXT DEFAULT ''",
                "ALTER TABLE media_cache ADD COLUMN IF NOT EXISTS media_type TEXT DEFAULT 'audio'",
                "ALTER TABLE media_cache ADD COLUMN IF NOT EXISTS title TEXT DEFAULT ''",
                "ALTER TABLE sub_logs ADD COLUMN IF NOT EXISTS channel_id TEXT DEFAULT ''",
                "ALTER TABLE sub_logs ADD COLUMN IF NOT EXISTS user_id BIGINT DEFAULT 0",
                "ALTER TABLE sub_logs ADD COLUMN IF NOT EXISTS first_name TEXT DEFAULT ''",
                "ALTER TABLE sub_logs ADD COLUMN IF NOT EXISTS username TEXT DEFAULT ''",
                "ALTER TABLE sub_logs ADD COLUMN IF NOT EXISTS subscribed_at TEXT DEFAULT ''",
            ]
            for m_sql in col_migrations:
                try:
                    cur.execute(m_sql)
                except Exception:
                    conn.rollback()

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

                cur.execute(f"SELECT cache_id, file_id, media_type, title FROM media_cache WHERE cache_id IS NOT NULL LIMIT {MAX_MEDIA_CACHE}")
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
        log(f"✅ Supabase RAM'ga yuklandi: {len(MEM['users'])} user, {len(MEM['media_cache'])} kesh. CFFI={HAS_CFFI}")
    except Exception as e:
        log(f"Supabase yuklash xatosi: {e}")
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
    except Exception as e:
        log(f"DB sync: {e}")
        try:
            conn.rollback()
        except Exception:
            pass
    finally:
        put_pg_conn(conn)


def background_supabase_sync_worker():
    while True:
        time.sleep(8)
        try:
            flush_sync_queue_to_supabase()
        except Exception as e:
            log(f"sync worker: {e}")


def cleanup_worker():
    tick = 0
    while True:
        time.sleep(120)
        tick += 1
        try:
            now = time.time()
            for fn in os.listdir("downloads"):
                fp = os.path.join("downloads", fn)
                if os.path.isfile(fp) and (now - os.path.getmtime(fp) > 900):
                    os.remove(fp)
            if tick % 3 == 0:
                gc.collect()
            if PUBLIC_URL and tick % 4 == 0:
                try:
                    HTTP.get(PUBLIC_URL + "/", timeout=8.0)
                except Exception:
                    pass
        except Exception as e:
            log(f"cleanup: {e}")


# ==========================================
# 4. O'ZBEKCHA AQLLI IMLO TUZATGICH VA 9 TA BAZALI GLOBAL QIDIRUV
# ==========================================
CYR = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "j", "з": "z", "и": "i",
    "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
    "у": "u", "ф": "f", "х": "h", "ц": "s", "ч": "ch", "ш": "sh", "щ": "sh", "ъ": "", "ы": "i", "ь": "",
    "э": "e", "ю": "yu", "я": "ya", "ў": "o'", "қ": "q", "ғ": "g'", "ҳ": "h"
}
NOISE = {
    "official", "video", "music", "audio", "lyrics", "lyric", "hd", "hq", "mp3", "klip", "clip", "tekst",
    "new", "yangi", "skachat", "скачать", "текст", "клип", "музыка", "видео", "premyera", "премьера", "feat", "ft"
}


def translit_lat(s: str) -> str:
    return "".join(CYR.get(ch, ch) for ch in (s or "").lower())


def phon_key(s: str) -> str:
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", (s or "").lower())
    s = translit_lat(s)
    s = re.sub(r"[ʻʼ‘’`'´]", "", s)
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    s = s.replace("kh", "h").replace("x", "h").replace("q", "k").replace("w", "v").replace("ph", "f").replace("ck", "k")
    s = re.sub(r"(.)\1+", r"\1", s)
    return " ".join(w for w in s.split() if w not in NOISE)


def _clean_uz_query(q: str) -> str:
    q = re.sub(r"[ʻʼ‘’`'´]", "", q)
    q = re.sub(r"\(.*?\)|\[.*?\]", "", q)
    return " ".join(q.split())


def match_score(query: str, cand: str) -> float:
    qk, ck = phon_key(query), phon_key(cand)
    if not qk or not ck:
        return 0.0
    qt, ct = qk.split(), ck.split()
    hit = 0
    for a in qt:
        if (len(a) >= 3 and a in ck) or any(SequenceMatcher(None, a, c).ratio() >= 0.78 for c in ct):
            hit += 1
    overlap = hit / len(qt)
    ratio = SequenceMatcher(None, qk, ck).ratio()
    sub = 1.0 if qk in ck else 0.0
    return min(1.0, 0.65 * overlap + 0.20 * ratio + 0.15 * sub)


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


UZ_SPELL_FIXES = [
    (r"\btabibm\b", "tabibim"),
    (r"\bsoginm\b", "sogindim"),
    (r"\bsevam\b", "sevaman"),
    (r"\byiglam\b", "yiglama"),
    (r"\bmuhammad\s+ziyo\b", "muhammadziyo"),
    (r"\bmuhamad\s*ziyo\b", "muhammadziyo"),
    (r"\bjaloliddin\s+ahmadaliyev\b", "jaloliddin ahmadaliyev"),
    (r"\bjalolidin\b", "jaloliddin"),
    (r"\bshoxrux\b", "shohruhxon"),
    (r"\bshohruh\b", "shohruhxon"),
    (r"\bmister\s+qaha\b", "mr qaha"),
    (r"\bortiq\s+otajonov\b", "ortiq otajonov"),
]


def _fix_uz_spelling(q: str) -> str:
    s = q.lower().strip()
    for pat, rep in UZ_SPELL_FIXES:
        s = re.sub(pat, rep, s)
    s = re.sub(r"([bdfgklmnpqrstvxyz])m\b", r"\1im", s)
    return " ".join(s.split())


def _resolve_lyrics_to_song_titles(query: str):
    if len(query.split()) < 3:
        return []
    found = []
    try:
        r = smart_get("https://lrclib.net/api/search", params={"q": query}, timeout=1.6)
        if r and r.status_code == 200:
            for item in (r.json() or [])[:2]:
                tn = (item.get("trackName") or "").strip()
                an = (item.get("artistName") or "").strip()
                if tn:
                    full = f"{an} - {tn}" if an else tn
                    if full not in found:
                        found.append(full)
    except Exception:
        pass
    return found[:2]


def _build_query_variants(query: str):
    q = " ".join(query.strip().split())
    ql = q.lower()
    variants = [q]
    fixed = _fix_uz_spelling(ql)
    if fixed != ql and fixed not in variants:
        variants.append(fixed)
    if re.search(r"[а-яёўқғҳ]", ql):
        lat = translit_lat(ql)
        if lat not in variants:
            variants.append(lat)
    else:
        cyr = _latin_to_cyrillic_uz(fixed)
        if cyr != fixed and cyr not in variants:
            variants.append(cyr)
        cyr_ru = cyr.replace("қ", "к").replace("ғ", "г").replace("ҳ", "х").replace("ў", "у")
        if cyr_ru != cyr and cyr_ru not in variants:
            variants.append(cyr_ru)
    if len(q.split()) >= 3:
        for lt in _resolve_lyrics_to_song_titles(q):
            if lt.lower() not in [v.lower() for v in variants]:
                variants.append(lt)
    return variants[:4]


def _score_relevance(title: str, variants: list) -> int:
    return int(100 * max((match_score(v, title) for v in variants), default=0.0))


# ---------- yt-dlp umumiy ----------
def is_youtube(u: str) -> bool:
    return bool(re.search(r"(youtube\.com|youtu\.be)", u or "", re.I))


def is_tiktok(u: str) -> bool:
    return "tiktok.com" in (u or "").lower()


def yt_video_id(u: str):
    m = re.search(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([A-Za-z0-9_-]{11})", u or "")
    return m.group(1) if m else None


class _CookieCopy:
    def __enter__(self):
        self.p = None
        if COOKIE_SRC and os.path.exists(COOKIE_SRC):
            self.p = f"/tmp/ck_{secrets.token_hex(4)}.txt"
            try:
                shutil.copy(COOKIE_SRC, self.p)
            except Exception:
                self.p = None
        return self.p

    def __exit__(self, *a):
        safe_remove(self.p)


def ydl_common(target: str, cookie_path=None) -> dict:
    o = {
        "quiet": True, "no_warnings": True, "noprogress": True, "cachedir": False,
        "socket_timeout": 10, "retries": 2, "fragment_retries": 2, "extractor_retries": 2,
        "geo_bypass": True, "ffmpeg_location": FFMPEG_BIN, "http_headers": UZ_HEADERS,
    }
    px = get_proxy_for_url(target)
    if px:
        o["proxy"] = px
    if cookie_path:
        o["cookiefile"] = cookie_path
    if YT_CLIENTS:
        o["extractor_args"] = {"youtube": {"player_client": YT_CLIENTS}}
    return o


def ytdlp_search_flat(prefix: str, query: str, n: int):
    target = f"{prefix}{n}:{query}"
    o = ydl_common(target)
    o.update({"extract_flat": "in_playlist", "skip_download": True, "playlistend": n})
    with yt_dlp.YoutubeDL(o) as ydl:
        info = ydl.extract_info(target, download=False)
    return [e for e in ((info or {}).get("entries") or []) if e]


AUDIO_OK_EXT = (".mp3", ".m4a")
IMG_EXT = (".jpg", ".jpeg", ".png", ".webp")


def to_mp3(path: str) -> str:
    out = os.path.splitext(path)[0] + "_c.mp3"
    try:
        subprocess.run([FFMPEG_BIN, "-y", "-i", path, "-vn", "-c:a", "libmp3lame", "-b:a", "128k", out],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=70, check=True)
        safe_remove(path)
        return out
    except Exception as e:
        log(f"ffmpeg: {e}")
        safe_remove(out)
        return path


def _cleanup_uid(uid: str):
    for p in glob.glob(f"downloads/{uid}*"):
        safe_remove(p)


def ytdlp_fetch(url: str, mode: str = "audio", min_dur: int = 0):
    uid = secrets.token_hex(5)
    with YT_SEM:
        with _CookieCopy() as ck:
            o = ydl_common(url, ck)
            o.update({
                "outtmpl": f"downloads/{uid}.%(ext)s", "noplaylist": True, "playlist_items": "1",
                "max_filesize": MAX_TG_BYTES,
            })
            if mode == "audio":
                o["format"] = ("bestaudio[ext=m4a][protocol^=http]/bestaudio[ext=mp3][protocol^=http]/"
                               "bestaudio[protocol^=http]/bestaudio/best")
            else:
                o["format"] = ("b[ext=mp4][height<=720][filesize?<48M]/b[ext=mp4][filesize?<48M]/"
                               "b[filesize?<48M]/b/best")
            try:
                with yt_dlp.YoutubeDL(o) as ydl:
                    info = ydl.extract_info(url, download=True)
            except Exception as e:
                log(f"yt-dlp [{url[:55]}]: {str(e)[:140]}")
                _cleanup_uid(uid)
                return None
    if not info:
        _cleanup_uid(uid)
        return None
    if info.get("entries"):
        ents = [e for e in info["entries"] if e]
        info = ents[0] if ents else None
        if not info:
            _cleanup_uid(uid)
            return None
    files = [p for p in glob.glob(f"downloads/{uid}.*") if not p.endswith((".part", ".ytdl"))]
    if not files:
        return None
    path = max(files, key=os.path.getsize)
    size = os.path.getsize(path)
    dur = int(info.get("duration") or 0)
    if size < 20_000 or size > MAX_TG_BYTES or (min_dur and dur and dur < min_dur):
        _cleanup_uid(uid)
        return None
    ext = os.path.splitext(path)[1].lower()
    res = {
        "path": path, "title": info.get("title") or "Media",
        "performer": (info.get("artist") or info.get("uploader") or "").strip(),
        "dur": dur, "ext": ext, "src": "yt-dlp"
    }
    if mode == "audio":
        if ext not in AUDIO_OK_EXT:
            newp = to_mp3(path)
            res["path"], res["ext"] = newp, os.path.splitext(newp)[1].lower()
            if res["ext"] not in AUDIO_OK_EXT:
                safe_remove(newp)
                return None
    else:
        res["kind"] = "photo" if ext in IMG_EXT else ("video" if ext in (".mp4", ".mov", ".m4v") else "document")
    return res


# ---------- Global Qidiruv Manbalari (9 ta MDH/UZ MP3 sayti + Global API) ----------
HITMOTOP_HOSTS = ["https://uz.hitmotop.com", "https://rus.hitmotop.com", "https://eu.hitmotop.com"]


def _mk_item(mp3, full, title, artist, dur_sec, dur_raw, referer, source="direct"):
    return {
        "id": mp3, "title": full, "raw_title": title, "performer": artist, "url": mp3,
        "duration": format_duration(dur_sec) or dur_raw, "dur_sec": dur_sec, "referer": referer, "source": source
    }


def _src_hitmotop_host(host: str, query: str, limit: int = 25):
    try:
        r = smart_get(f"{host}/search?q={quote_plus(query)}", headers={"Referer": f"{host}/"}, timeout=2.5)
        if not r or r.status_code != 200:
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
            out.append(_mk_item(mp3, full, title or full, artist, parse_dur_to_sec(dur_raw), dur_raw, f"{host}/"))
        return out
    except Exception:
        return []


def _src_mp3party(query: str, limit: int = 20):
    try:
        r = smart_get(f"https://mp3party.net/search?q={quote_plus(query)}", headers={"Referer": "https://mp3party.net/"}, timeout=2.5)
        if not r or r.status_code != 200:
            return []
        soup = BeautifulSoup(r.text, "html.parser")
        out = []
        for el in soup.select(".track-item")[:limit]:
            mp3 = el.get("data-js-url") or ""
            if not mp3.startswith("http"):
                continue
            a_el, t_el = el.select_one(".track-item__artist"), el.select_one(".track-item__name")
            artist = a_el.get_text(strip=True) if a_el else ""
            title = t_el.get_text(strip=True) if t_el else ""
            if not title:
                continue
            full = f"{artist} - {title}" if artist else title
            d_el = el.select_one(".track-item__time")
            dur_raw = d_el.get_text(strip=True) if d_el else ""
            out.append(_mk_item(mp3, full, title, artist, parse_dur_to_sec(dur_raw), dur_raw, "https://mp3party.net/"))
        return out
    except Exception:
        return []


def _src_sefon(query: str, limit: int = 20):
    try:
        r = smart_get(f"https://sefon.pro/search/{quote(query)}/", headers={"Referer": "https://sefon.pro/"}, timeout=2.5)
        if not r or r.status_code != 200:
            return []
        soup = BeautifulSoup(r.text, "html.parser")
        out = []
        for el in soup.select(".mp3")[:limit]:
            mp3 = el.get("data-mp3") or ""
            if not mp3.startswith("http"):
                continue
            a_el, t_el = el.select_one(".artist_name"), el.select_one(".song_name")
            artist = a_el.get_text(strip=True) if a_el else ""
            title = t_el.get_text(strip=True) if t_el else ""
            if not title:
                continue
            full = f"{artist} - {title}" if artist else title
            d_el = el.select_one(".duration")
            dur_raw = d_el.get_text(strip=True) if d_el else ""
            out.append(_mk_item(mp3, full, title, artist, parse_dur_to_sec(dur_raw), dur_raw, "https://sefon.pro/"))
        return out
    except Exception:
        return []


def _src_drivemusic(query: str, limit: int = 18):
    try:
        r = smart_get(f"https://drivemusic.club/?do=search&subaction=search&story={quote_plus(query)}",
                      headers={"Referer": "https://drivemusic.club/"}, timeout=2.5)
        if not r or r.status_code != 200:
            return []
        soup = BeautifulSoup(r.text, "html.parser")
        out = []
        for el in soup.select(".popular-play-item, .music-popular-wrapper .popular-play-item")[:limit]:
            btn = el.select_one("[data-url]")
            mp3 = btn.get("data-url") if btn else ""
            if not mp3 or not mp3.startswith("http"):
                continue
            a_el = el.select_one(".popular-play-author")
            t_el = el.select_one(".popular-play-name")
            artist = a_el.get_text(strip=True) if a_el else ""
            title = t_el.get_text(strip=True) if t_el else ""
            if not title:
                continue
            full = f"{artist} - {title}" if artist else title
            d_el = el.select_one(".popular-download-number")
            dur_raw = d_el.get_text(strip=True) if d_el else ""
            out.append(_mk_item(mp3, full, title, artist, parse_dur_to_sec(dur_raw), dur_raw, "https://drivemusic.club/"))
        return out
    except Exception:
        return []


def _src_zaycev(query: str, limit: int = 18):
    try:
        r = smart_get(f"https://zaycev.net/search.html?query_search={quote_plus(query)}",
                      headers={"Referer": "https://zaycev.net/"}, timeout=2.5)
        if not r or r.status_code != 200:
            return []
        soup = BeautifulSoup(r.text, "html.parser")
        out = []
        for el in soup.select("[data-url]")[:limit]:
            mp3 = el.get("data-url") or ""
            if not mp3.startswith("http") or ".mp3" not in mp3.lower():
                continue
            a_el = el.select_one(".musicset-track__artist")
            t_el = el.select_one(".musicset-track__track-name")
            artist = a_el.get_text(strip=True) if a_el else ""
            title = t_el.get_text(strip=True) if t_el else ""
            if not title:
                continue
            full = f"{artist} - {title}" if artist else title
            d_el = el.select_one(".musicset-track__duration")
            dur_raw = d_el.get_text(strip=True) if d_el else ""
            out.append(_mk_item(mp3, full, title, artist, parse_dur_to_sec(dur_raw), dur_raw, "https://zaycev.net/"))
        return out
    except Exception:
        return []


def _src_muzmo(query: str, limit: int = 18):
    try:
        r = smart_get(f"https://muzmo.cc/search?q={quote_plus(query)}",
                      headers={"Referer": "https://muzmo.cc/"}, timeout=2.5)
        if not r or r.status_code != 200:
            return []
        soup = BeautifulSoup(r.text, "html.parser")
        out = []
        for el in soup.select(".block-track, .mz-track")[:limit]:
            a_tag = el.select_one("a[href*='.mp3']")
            mp3 = a_tag.get("href") if a_tag else ""
            if not mp3:
                continue
            if mp3.startswith("/"):
                mp3 = "https://muzmo.cc" + mp3
            if not mp3.startswith("http"):
                continue
            txt = el.get_text(" ", strip=True)
            if " - " in txt:
                artist, title = [x.strip() for x in txt.split(" - ", 1)]
                title = re.sub(r"\s+\d+:\d+.*$", "", title).strip()
            else:
                artist, title = "", re.sub(r"\s+\d+:\d+.*$", "", txt).strip()
            if not title:
                continue
            full = f"{artist} - {title}" if artist else title
            out.append(_mk_item(mp3, full, title, artist, 0, "", "https://muzmo.cc/"))
        return out
    except Exception:
        return []


def _src_vmuzike(query: str, limit: int = 18):
    try:
        r = smart_get(f"https://vmuzike.net/search?q={quote_plus(query)}",
                      headers={"Referer": "https://vmuzike.net/"}, timeout=2.5)
        if not r or r.status_code != 200:
            return []
        soup = BeautifulSoup(r.text, "html.parser")
        out = []
        for el in soup.select("[data-mp3], [data-url]")[:limit]:
            mp3 = el.get("data-mp3") or el.get("data-url") or ""
            if not mp3.startswith("http"):
                continue
            a_el = el.select_one(".artist, .track-artist")
            t_el = el.select_one(".title, .track-title, .name")
            artist = a_el.get_text(strip=True) if a_el else ""
            title = t_el.get_text(strip=True) if t_el else ""
            if not title:
                continue
            full = f"{artist} - {title}" if artist else title
            out.append(_mk_item(mp3, full, title, artist, 0, "", "https://vmuzike.net/"))
        return out
    except Exception:
        return []


def _src_audius(query: str, limit: int = 8):
    try:
        r = smart_get("https://discoveryprovider.audius.co/v1/tracks/search",
                      params={"query": query, "app_name": "TaronaUzBot"}, timeout=2.0)
        if not r or r.status_code != 200:
            return []
        out = []
        for tr in (r.json().get("data") or [])[:limit]:
            tid, title = tr.get("id"), (tr.get("title") or "").strip()
            artist = ((tr.get("user") or {}).get("name") or "").strip()
            dur = int(tr.get("duration") or 0)
            if not tid or not title or dur < 45 or dur > 720:
                continue
            full = f"{artist} - {title}" if artist else title
            mp3 = f"https://discoveryprovider.audius.co/v1/tracks/{tid}/stream?app_name=TaronaUzBot"
            out.append(_mk_item(mp3, full, title, artist, dur, "", "https://audius.co/", source="audius"))
        return out
    except Exception:
        return []


def _meta_item(prefix, ident, title, artist, dur):
    full = f"{artist} - {title}" if artist else title
    return {
        "id": f"{prefix}_{ident}", "title": full, "raw_title": title, "performer": artist,
        "url": f"meta://{full}", "duration": format_duration(dur), "dur_sec": dur, "referer": "", "source": "meta"
    }


def _src_itunes(query: str, country: str = "UZ", limit: int = 10):
    try:
        r = smart_get("https://itunes.apple.com/search",
                      params={"term": query, "media": "music", "entity": "song", "country": country, "limit": limit}, timeout=2.0)
        if not r or r.status_code != 200:
            return []
        out = []
        for it in (r.json().get("results") or []):
            title, artist = (it.get("trackName") or "").strip(), (it.get("artistName") or "").strip()
            if title:
                out.append(_meta_item("it", it.get("trackId"), title, artist, int(it.get("trackTimeMillis") or 0) // 1000))
        return out
    except Exception:
        return []


def _src_deezer(query: str, limit: int = 10):
    try:
        r = smart_get(f"https://api.deezer.com/search?q={quote_plus(query)}&limit={limit}", timeout=2.0)
        if not r or r.status_code != 200:
            return []
        out = []
        for d in (r.json().get("data") or []):
            title, artist = (d.get("title") or "").strip(), ((d.get("artist") or {}).get("name") or "").strip()
            if title:
                out.append(_meta_item("dz", d.get("id"), title, artist, int(d.get("duration") or 0)))
        return out
    except Exception:
        return []


def _src_soundcloud(query: str, limit: int = 10):
    try:
        out = []
        for e in ytdlp_search_flat("scsearch", query, limit):
            url = e.get("url") or e.get("webpage_url") or ""
            title = (e.get("title") or "").strip()
            dur = int(e.get("duration") or 0)
            if not url.startswith("http") or not title or (dur and dur < 60) or dur > 720:
                continue
            artist = (e.get("uploader") or "").strip()
            full = title if (" - " in title or not artist or artist.lower() in title.lower()) else f"{artist} - {title}"
            out.append({
                "id": url, "title": full, "raw_title": title, "performer": artist, "url": url,
                "duration": format_duration(dur), "dur_sec": dur, "referer": "", "source": "sc"
            })
        return out
    except Exception as e:
        log(f"scsearch: {str(e)[:100]}")
        return []


def _src_yt_flat(query: str, limit: int = 10):
    try:
        out = []
        for e in ytdlp_search_flat("ytsearch", query, limit):
            vid = e.get("url") or (f"https://www.youtube.com/watch?v={e['id']}" if e.get("id") else "")
            title, dur = (e.get("title") or "").strip(), int(e.get("duration") or 0)
            if not vid or not title or dur > 720 or (dur and dur < 45):
                continue
            out.append({
                "id": vid, "title": title, "raw_title": title,
                "performer": (e.get("uploader") or e.get("channel") or "").strip(), "url": vid,
                "duration": format_duration(dur), "dur_sec": dur, "referer": "", "source": "yt"
            })
        return out
    except Exception as e:
        log(f"ytsearch: {str(e)[:100]}")
        return []


SRC_BONUS = {"direct": 38, "sc": 22, "yt": 14, "meta": 12, "audius": 4}


def search_music(query: str):
    clean_q = " ".join(query.strip().split())[:120]
    if not clean_q:
        return []
    q_key = clean_q.lower()
    now = time.time()
    cq = QUERY_RESULT_CACHE.get(q_key)
    if cq and (now - cq["ts"] < QUERY_CACHE_TTL) and len(cq["entries"]) >= 8:
        return cq["entries"]

    variants = _build_query_variants(clean_q)
    jobs = []
    for v in variants[:3]:
        jobs.append((_src_hitmotop_host, (HITMOTOP_HOSTS[0], v, 25)))
        jobs.append((_src_hitmotop_host, (HITMOTOP_HOSTS[1], v, 18)))
        jobs.append((_src_mp3party, (v, 18)))
        jobs.append((_src_sefon, (v, 18)))
        jobs.append((_src_drivemusic, (v, 15)))
        jobs.append((_src_zaycev, (v, 15)))
        jobs.append((_src_muzmo, (v, 15)))
        jobs.append((_src_vmuzike, (v, 15)))

    v0 = variants[0]
    v_best = variants[1] if len(variants) > 1 else v0
    jobs += [
        (_src_hitmotop_host, (HITMOTOP_HOSTS[2], v0, 15)),
        (_src_itunes, (v_best, "UZ", 10)),
        (_src_deezer, (v_best, 10)),
        (_src_soundcloud, (v_best, 10)),
        (_src_yt_flat, (v_best, 10)),
        (_src_audius, (v0, 8)),
    ]

    futs = [FAST_POOL.submit(f, *a) for f, a in jobs]
    pool_, t0 = [], time.time()
    uz_direct_hits = 0

    try:
        for fut in as_completed(futs, timeout=2.0):
            try:
                items = fut.result() or []
            except Exception:
                items = []
            for it in items:
                rel = _score_relevance(it["title"], variants)
                if rel < 35 and it.get("source") in ("audius", "meta"):
                    continue
                if it.get("source") == "direct" and rel >= 45:
                    uz_direct_hits += 1
                pool_.append((rel + SRC_BONUS.get(it.get("source"), 0), it))
            if time.time() - t0 >= 1.2 and uz_direct_hits >= 14:
                break
    except FutTimeout:
        pass

    def _dedupe(pairs, cap=30):
        pairs.sort(key=lambda x: x[0], reverse=True)
        seen, out = set(), []
        for _, it in pairs:
            k = phon_key(it["title"])[:60]
            if not k or k in seen:
                continue
            seen.add(k)
            out.append(it)
            if len(out) >= cap:
                break
        return out

    final = _dedupe(pool_)

    if len(final) < 5:
        fb = variants[1] if len(variants) > 1 else clean_q
        words = fb.split()
        short_fb = " ".join(words[:2]) if len(words) > 2 else fb
        extra = [
            FAST_POOL.submit(_src_yt_flat, f"{fb} qo'shiq", 12),
            FAST_POOL.submit(_src_soundcloud, fb, 12),
            FAST_POOL.submit(_src_hitmotop_host, HITMOTOP_HOSTS[0], short_fb, 15),
            FAST_POOL.submit(_src_sefon, short_fb, 15),
            FAST_POOL.submit(_src_drivemusic, short_fb, 15),
        ]
        try:
            for ef in as_completed(extra, timeout=1.8):
                try:
                    for it in (ef.result() or []):
                        rel = _score_relevance(it["title"], variants)
                        if rel >= 30:
                            pool_.append((rel + SRC_BONUS.get(it.get("source"), 0), it))
                except Exception:
                    continue
        except FutTimeout:
            pass
        final = _dedupe(pool_)

    if final:
        _lru_set(QUERY_RESULT_CACHE, q_key, {"ts": now, "entries": final}, 1200)
    return final


# ==========================================
# 5. YUKLASH MOTORI (curl_cffi + parallel poyga + oldindan keshlash)
# ==========================================
def http_download(url: str, dest: str, headers=None, min_bytes: int = 30_000, timeout: float = 14.0) -> bool:
    px = get_proxy_for_url(url)
    hdrs = dict(UZ_HEADERS)
    if headers:
        hdrs.update(headers)

    if HAS_CFFI and cffi_requests:
        proxies = {"http": px, "https": px} if px else None
        for prof in (random.choice(CFFI_PROFILES), "chrome120"):
            try:
                with HTTP_DL_SEM:
                    r = cffi_requests.get(
                        url, headers=hdrs, proxies=proxies,
                        impersonate=prof, timeout=timeout, allow_redirects=True
                    )
                    ctype = (r.headers.get("content-type") or "").lower()
                    if r.status_code in (200, 206) and "text/html" not in ctype and "json" not in ctype:
                        data = r.content
                        if min_bytes <= len(data) <= MAX_TG_BYTES:
                            with open(dest, "wb") as f:
                                f.write(data)
                            return True
            except Exception as e:
                log(f"cffi_dl [{url[:45]}]: {str(e)[:70]}")
                safe_remove(dest)

    try:
        with HTTP_DL_SEM:
            client = httpx.Client(proxy=px, timeout=httpx.Timeout(timeout, connect=5.0), follow_redirects=True, headers=hdrs) if (px and not PROXY_ALL) else HTTP
            try:
                with client.stream("GET", url, headers=hdrs, timeout=httpx.Timeout(timeout, connect=5.0)) as r:
                    if r.status_code not in (200, 206):
                        return False
                    ctype = (r.headers.get("content-type") or "").lower()
                    if "text/html" in ctype or "json" in ctype:
                        return False
                    size = 0
                    with open(dest, "wb") as f:
                        for chunk in r.iter_bytes(65536):
                            size += len(chunk)
                            if size > MAX_TG_BYTES:
                                raise ValueError("fayl juda katta")
                            f.write(chunk)
            finally:
                if client is not HTTP:
                    client.close()
        if size < min_bytes:
            safe_remove(dest)
            return False
        return True
    except Exception as e:
        log(f"http_download [{url[:50]}]: {str(e)[:80]}")
        safe_remove(dest)
        return False


def race(funcs, pool, timeout: float = 15.0):
    if not funcs:
        return None
    futs = [pool.submit(f) for f in funcs]
    winner = None
    try:
        for fut in as_completed(futs, timeout=timeout):
            try:
                res = fut.result()
            except Exception as e:
                log(f"race: {str(e)[:100]}")
                res = None
            if res:
                winner = res
                break
    except FutTimeout:
        pass
    keep = winner.get("path") if winner else None

    def _discard(f, kp=keep):
        try:
            r = f.result()
            if r and r.get("path") and r["path"] != kp:
                safe_remove(r["path"])
        except Exception:
            pass

    for f in futs:
        f.add_done_callback(_discard)
    return winner


def dl_direct(item: dict):
    urls_to_try = [item["url"]]
    if "hitmotop.com" in item["url"]:
        for dom in ("eu.hitmotop.com", "rus.hitmotop.com", "mp3.hitmotop.com"):
            alt = re.sub(r"https?://[^/]+", f"https://{dom}", item["url"])
            if alt not in urls_to_try:
                urls_to_try.append(alt)

    for u in urls_to_try:
        dest = f"downloads/{secrets.token_hex(5)}.mp3"
        host = urlparse(u)
        referer = item.get("referer") or f"{host.scheme}://{host.netloc}/"
        headers = {
            "Referer": referer,
            "Origin": f"{host.scheme}://{host.netloc}",
            "Accept": "*/*",
            "Accept-Encoding": "identity"
        }
        if http_download(u, dest, headers=headers, timeout=14.0):
            return {
                "path": dest,
                "title": item.get("raw_title") or item["title"],
                "performer": item.get("performer", ""),
                "dur": item.get("dur_sec", 0),
                "ext": ".mp3",
                "src": "direct"
            }
    return None


def find_direct_candidates(title: str, n: int = 3):
    variants = _build_query_variants(title)
    v0 = variants[0]
    jobs = [
        (_src_hitmotop_host, (HITMOTOP_HOSTS[0], v0, 8)),
        (_src_hitmotop_host, (HITMOTOP_HOSTS[1], v0, 8)),
        (_src_hitmotop_host, (HITMOTOP_HOSTS[2], v0, 8)),
        (_src_mp3party, (v0, 6)),
        (_src_sefon, (v0, 6)),
        (_src_drivemusic, (v0, 6)),
        (_src_zaycev, (v0, 6)),
        (_src_muzmo, (v0, 6)),
        (_src_vmuzike, (v0, 6)),
    ]
    futs = [FAST_POOL.submit(f, *a) for f, a in jobs]
    pool_ = []
    try:
        for fut in as_completed(futs, timeout=2.5):
            for it in (fut.result() or []):
                sc = match_score(title, it["title"])
                if sc >= 0.42:
                    pool_.append((sc, it))
    except FutTimeout:
        pass
    pool_.sort(key=lambda x: x[0], reverse=True)
    seen, out = set(), []
    for _, it in pool_:
        if it["url"] not in seen:
            seen.add(it["url"])
            out.append(it)
        if len(out) >= n:
            break
    return out


def dl_via_direct_search(item: dict):
    cands = find_direct_candidates(item["title"], 3)
    if not cands:
        return None
    return race([lambda c=c: dl_direct(c) for c in cands], DL_POOL, timeout=13.0)


def piped_streams(video_id: str):
    for inst in PIPED_LIST:
        try:
            r = smart_get(f"{inst}/streams/{video_id}", timeout=4.0)
            if r and r.status_code == 200:
                d = r.json()
                if d.get("audioStreams") or d.get("videoStreams"):
                    return d
        except Exception:
            continue
    return None


def dl_piped_audio(url: str):
    vid = yt_video_id(url)
    d = piped_streams(vid) if vid else None
    if not d:
        return None
    streams = [s for s in (d.get("audioStreams") or []) if s.get("url")]
    streams.sort(key=lambda s: (0 if "mp4" in (s.get("mimeType") or "").lower() else 1,
                                0 if (s.get("bitrate") or 0) <= 160000 else 1, -(s.get("bitrate") or 0)))
    for s in streams[:2]:
        dest = f"downloads/{secrets.token_hex(5)}.m4a"
        if http_download(s["url"], dest, timeout=14.0):
            return {"path": dest, "title": d.get("title") or "Audio", "performer": d.get("uploader") or "",
                    "dur": int(d.get("duration") or 0), "ext": ".m4a", "src": "piped"}
    return None


def dl_piped_video(url: str):
    vid = yt_video_id(url)
    d = piped_streams(vid) if vid else None
    if not d:
        return None
    vs = [s for s in (d.get("videoStreams") or []) if s.get("url") and not s.get("videoOnly")
          and "mp4" in (s.get("mimeType") or "").lower() and (s.get("height") or 0) <= 720]
    vs.sort(key=lambda s: -(s.get("height") or 0))
    for s in vs[:2]:
        dest = f"downloads/{secrets.token_hex(5)}.mp4"
        if http_download(s["url"], dest, timeout=25.0, min_bytes=50_000):
            return {"path": dest, "title": d.get("title") or "Video", "performer": "", "dur": int(d.get("duration") or 0),
                    "ext": ".mp4", "kind": "video", "src": "piped"}
    return None


def dl_cobalt(url: str, mode: str = "video"):
    if not COBALT_API_URL:
        return None
    try:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if COBALT_API_KEY:
            headers["Authorization"] = f"Api-Key {COBALT_API_KEY}"
        payload = {"url": url, "downloadMode": "audio" if mode == "audio" else "auto",
                   "audioFormat": "mp3", "videoQuality": "720"}
        r = smart_post(COBALT_API_URL, json_body=payload, headers=headers, timeout=8.0)
        if not r or r.status_code != 200:
            return None
        data = r.json()
        dl = data.get("url")
        if not dl:
            return None
        ext = ".mp3" if mode == "audio" else ".mp4"
        dest = f"downloads/{secrets.token_hex(5)}{ext}"
        if http_download(dl, dest, timeout=25.0, min_bytes=20_000):
            res = {"path": dest, "title": data.get("filename") or "Media", "performer": "", "dur": 0, "ext": ext, "src": "cobalt"}
            if mode != "audio":
                res["kind"] = "video"
            return res
    except Exception as e:
        log(f"cobalt: {str(e)[:80]}")
    return None


def dl_tikwm(url: str, audio: bool = False):
    try:
        r = smart_post("https://www.tikwm.com/api/", data={"url": url, "hd": "1"}, timeout=8.0)
        if not r:
            return None
        d = (r.json() or {}).get("data") or {}
        link = d.get("music") if audio else (d.get("hdplay") or d.get("play"))
        if not link:
            return None
        if link.startswith("/"):
            link = "https://www.tikwm.com" + link
        ext = ".mp3" if audio else ".mp4"
        dest = f"downloads/{secrets.token_hex(5)}{ext}"
        if http_download(link, dest, timeout=25.0, min_bytes=20_000):
            res = {"path": dest, "title": (d.get("title") or "TikTok")[:100], "performer": "", "dur": int(d.get("duration") or 0),
                   "ext": ext, "src": "tikwm"}
            if not audio:
                res["kind"] = "video"
            return res
    except Exception as e:
        log(f"tikwm: {str(e)[:80]}")
    return None


def dl_yt_url(url: str):
    r = ytdlp_fetch(url, "audio")
    if r:
        return r
    return dl_piped_audio(url) or dl_cobalt(url, "audio")


def dl_sc_url(url: str):
    return ytdlp_fetch(url, "audio", min_dur=45)


def dl_via_sc_search(item: dict):
    q = _clean_uz_query(item["title"])
    ents = _src_soundcloud(q, 8)
    scored = sorted(((match_score(q, e["title"]), e) for e in ents), key=lambda x: x[0], reverse=True)
    for sc, e in scored[:3]:
        if sc < 0.35:
            break
        r = ytdlp_fetch(e["url"], "audio", min_dur=45)
        if r:
            return r
    return None


def dl_via_youtube_search(item: dict):
    q = _clean_uz_query(item["title"])
    ents = _src_yt_flat(q, 8)
    scored = sorted(((match_score(q, e["title"]), e) for e in ents), key=lambda x: x[0], reverse=True)
    for sc, e in scored[:3]:
        if sc < 0.35:
            break
        r = dl_yt_url(e["url"])
        if r:
            return r
    return None


def dl_any_url_audio(url: str):
    if is_youtube(url):
        return dl_yt_url(url)
    r = ytdlp_fetch(url, "audio")
    if r:
        return r
    if is_tiktok(url):
        return dl_tikwm(url, audio=True)
    return dl_cobalt(url, "audio")


def obtain_audio(item: dict):
    url, src = item.get("url") or "", item.get("source") or ""
    if src == "extract_url":
        return race([lambda: dl_any_url_audio(url)], STAGE_POOL, timeout=50.0)

    stage_a = []
    if src in ("direct", "audius") and url.startswith("http"):
        stage_a.append(lambda: dl_direct(item))
        stage_a.append(lambda: dl_via_sc_search(item))
    else:
        stage_a.append(lambda: dl_via_direct_search(item))
        if src == "sc":
            stage_a.append(lambda: dl_sc_url(url))
        elif src == "yt":
            stage_a.append(lambda: dl_yt_url(url))
        else:
            stage_a.append(lambda: dl_via_sc_search(item))

    res = race(stage_a, STAGE_POOL, timeout=15.0)
    if res:
        return res

    stage_b = [lambda: dl_via_youtube_search(item)]
    if src in ("direct", "audius"):
        stage_b.append(lambda: dl_via_direct_search(item))
    if src != "sc":
        stage_b.append(lambda: dl_via_sc_search(item))
    return race(stage_b, STAGE_POOL, timeout=22.0)


# --- Disk keshi (LRU) ---
FILE_CACHE = OrderedDict()
FILE_CACHE_LOCK = threading.Lock()
FILE_LOCKS = {}


def item_key(item: dict) -> str:
    return "a:" + (item.get("url") or item.get("title") or "")


def cache_file_get(key: str):
    with FILE_CACHE_LOCK:
        v = FILE_CACHE.get(key)
        if v and os.path.exists(v["path"]):
            FILE_CACHE.move_to_end(key)
            return dict(v)
        if v:
            FILE_CACHE.pop(key, None)
    return None


def cache_file_put(key: str, res: dict):
    try:
        ext = os.path.splitext(res["path"])[1] or ".mp3"
        d = os.path.join("downloads", "pre", hashlib.sha1(key.encode()).hexdigest()[:16])
        os.makedirs(d, exist_ok=True)
        name = os.path.splitext(safe_mp3_filename(res.get("performer", ""), res.get("title") or "audio"))[0] + ext
        dest = os.path.join(d, name)
        shutil.move(res["path"], dest)
        new = dict(res)
        new["path"], new["size"] = dest, os.path.getsize(dest)
    except Exception as e:
        log(f"cache put: {e}")
        return res
    with FILE_CACHE_LOCK:
        FILE_CACHE[key] = new
        FILE_CACHE.move_to_end(key)
        total = sum(v["size"] for v in FILE_CACHE.values())
        while total > FILE_CACHE_MAX and len(FILE_CACHE) > 1:
            _, old = FILE_CACHE.popitem(last=False)
            total -= old["size"]
            shutil.rmtree(os.path.dirname(old["path"]), ignore_errors=True)
    return dict(new)


def fetch_audio(item: dict):
    key = item_key(item)
    hit = cache_file_get(key)
    if hit:
        return hit
    lock = FILE_LOCKS.setdefault(key, threading.Lock())
    try:
        with lock:
            hit = cache_file_get(key)
            if hit:
                return hit
            res = obtain_audio(item)
            return cache_file_put(key, res) if res else None
    finally:
        FILE_LOCKS.pop(key, None)


def prefetch_top_results(entries: list):
    def _warm(it):
        try:
            if not get_cached_media(f"aud:{it['url']}", it["title"]):
                fetch_audio(it)
        except Exception:
            pass
    for it in entries[:5]:
        STAGE_POOL.submit(_warm, it)


def obtain_video(url: str):
    funcs = [lambda: ytdlp_fetch(url, "video")]
    if is_tiktok(url):
        funcs.append(lambda: dl_tikwm(url))
    if is_youtube(url):
        funcs.append(lambda: dl_piped_video(url))
    if COBALT_API_URL:
        funcs.append(lambda: dl_cobalt(url, "video"))
    return race(funcs, STAGE_POOL, timeout=70.0)


# ==========================================
# 6. FOYDALANUVCHI, KESH, ADMIN FUNKSIYALARI
# ==========================================
def register_chat(chat_id: int, chat_type: str = "private", username: str = ""):
    now = time.time()
    uname = (username or "").lstrip("@").lower()
    with MEM_LOCK:
        MEM["total_reqs"] += 1
        u = MEM["users"].get(chat_id)
        if not u:
            u = {"chat_type": chat_type, "username": uname, "lang": "uz", "is_banned": 0, "is_left": 0,
                 "joined_ts": now, "last_active": now}
            MEM["users"][chat_id] = u
        else:
            u["chat_type"] = chat_type
            if uname:
                u["username"] = uname
            if not u.get("lang"):
                u["lang"] = "uz"
            u["is_left"] = 0
            u["last_active"] = now
        SYNC_QUEUE["users"][chat_id] = (chat_id, u["chat_type"], u["username"], u["lang"],
                                        u["is_banned"], u["is_left"], u["joined_ts"], u["last_active"])


def set_user_lang(user_id: int, lang: str, username: str = ""):
    now = time.time()
    uname = (username or "").lstrip("@").lower()
    with MEM_LOCK:
        u = MEM["users"].get(user_id)
        if not u:
            u = {"chat_type": "private", "username": uname, "lang": lang, "is_banned": 0, "is_left": 0,
                 "joined_ts": now, "last_active": now}
            MEM["users"][user_id] = u
        else:
            u["lang"] = lang
            if uname:
                u["username"] = uname
            u["last_active"] = now
        SYNC_QUEUE["users"][user_id] = (user_id, u["chat_type"], u["username"], u["lang"],
                                        u["is_banned"], u["is_left"], u["joined_ts"], u["last_active"])


def mark_user_left_status(user_id: int, is_left: int):
    now = time.time()
    with MEM_LOCK:
        u = MEM["users"].get(user_id)
        if u:
            u["is_left"] = is_left
            SYNC_QUEUE["users"][user_id] = (user_id, u["chat_type"], u.get("username", ""), u["lang"],
                                            u["is_banned"], is_left, u["joined_ts"], now)


def is_admin(user_id: int) -> bool:
    if user_id == SUPER_ADMIN_ID and SUPER_ADMIN_ID != 0:
        return True
    with MEM_LOCK:
        return user_id in MEM["admins"]


def is_user_banned(user_id: int) -> bool:
    if is_admin(user_id):
        return False
    with MEM_LOCK:
        u = MEM["users"].get(user_id)
        return bool(u and u.get("is_banned") == 1)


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
            hit2 = MEM["title_cache"].get(nk) if nk else None
            if hit2:
                MEM["title_cache"].move_to_end(nk)
                return hit2
    return None


def save_cached_media(cache_id: str, file_id: str, media_type: str, title: str):
    with MEM_LOCK:
        _lru_set(MEM["media_cache"], cache_id, (file_id, media_type, title), MAX_MEDIA_CACHE)
        nk = normalize_title_key(title)
        if nk and media_type == "audio":
            _lru_set(MEM["title_cache"], nk, (file_id, media_type, title), MAX_MEDIA_CACHE)
        SYNC_QUEUE["media_cache"][cache_id] = (file_id, media_type, title)


def _fav_source(url: str) -> str:
    if url.startswith("meta://"):
        return "meta"
    if "soundcloud" in url:
        return "sc"
    if is_youtube(url):
        return "yt"
    return "direct" if url.startswith("http") else "meta"


def get_user_favorites(user_id: int):
    with MEM_LOCK:
        favs = list(MEM["favorites"].get(user_id, []))
    return [{"id": f["url"], "title": f["title"], "raw_title": f["title"], "performer": "", "url": f["url"],
             "duration": "", "dur_sec": 0, "referer": "", "source": _fav_source(f["url"])} for f in favs]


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
        exec_immediate_pg("INSERT INTO favorites (user_id, url, title, created_ts) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                          (user_id, url, title, now))
    else:
        exec_immediate_pg("DELETE FROM favorites WHERE user_id = %s AND url = %s", (user_id, url))
    return added


def get_all_targets():
    with MEM_LOCK:
        return [uid for uid, u in MEM["users"].items() if u.get("is_left", 0) == 0 and u.get("is_banned", 0) == 0]


# ==========================================
# 7. MAJBURIY OBUNA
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
    uid, cid, ctype = user_obj.id, ch["channel_id"], ch["channel_type"]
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
        if member.status == "restricted" and getattr(member, "is_member", True):
            return True, ch
        return False, ch
    except Exception as e:
        msg = str(e).lower()
        if "user not found" in msg or "participant_id_invalid" in msg:
            return False, ch
        log(f"get_chat_member [{cid}]: {str(e)[:90]}")
        return None, ch


def _refresh_sub_in_bg(user_obj):
    channels = get_channels_ram()
    if not channels:
        return
    not_sub = []
    for ch in channels:
        ok, _ = _check_single_channel_member(user_obj, ch)
        if ok is False:
            not_sub.append(ch)
    with MEM_LOCK:
        MEM["sub_ttl"][user_obj.id] = (time.time(), not_sub)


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
            entry = MEM["sub_ttl"].get(uid)
            if entry:
                ts, cached_not_sub = entry
                if not cached_not_sub:
                    if now - ts > 30.0:
                        MEM["sub_ttl"][uid] = (now, cached_not_sub)
                        FAST_POOL.submit(_refresh_sub_in_bg, user_obj)
                    return []
                elif now - ts < 3.0:
                    return cached_not_sub

    futs = [FAST_POOL.submit(_check_single_channel_member, user_obj, ch) for ch in channels]
    not_sub = []
    for f in futs:
        try:
            ok, ch = f.result(timeout=4.0)
        except Exception:
            continue
        cid = ch["channel_id"]
        if ok is None:
            continue
        if ok:
            with MEM_LOCK:
                already = any(l["channel_id"] == cid and l["user_id"] == uid for l in MEM["sub_logs"])
                if not already:
                    ch_ref = MEM["channels"].get(cid)
                    if ch_ref:
                        ch_ref["current_count"] += 1
                        SYNC_QUEUE["ch_joined"][cid] = SYNC_QUEUE["ch_joined"].get(cid, 0) + 1
                        log_item = {"channel_id": cid, "user_id": uid,
                                    "first_name": getattr(user_obj, "first_name", "") or "User",
                                    "username": getattr(user_obj, "username", "") or "",
                                    "subscribed_at": time.strftime("%Y-%m-%d %H:%M:%S")}
                        MEM["sub_logs"].append(log_item)
                        SYNC_QUEUE["sub_logs"].append(log_item)
                        if len(MEM["sub_logs"]) > 5000:
                            del MEM["sub_logs"][:1000]
                        reached = ch_ref["target_limit"] > 0 and ch_ref["current_count"] >= ch_ref["target_limit"]
                    else:
                        reached = False
                else:
                    reached = False
            if reached:
                remove_channel(cid)
        else:
            not_sub.append(ch)
            with MEM_LOCK:
                ch_ref = MEM["channels"].get(cid)
                if ch_ref:
                    ch_ref["shown_count"] += 1
                    SYNC_QUEUE["ch_shown"][cid] = SYNC_QUEUE["ch_shown"].get(cid, 0) + 1

    with MEM_LOCK:
        MEM["sub_ttl"][uid] = (now, not_sub)
    return not_sub


@bot.chat_join_request_handler()
def handle_join_request(req: types.ChatJoinRequest):
    cid, uid = str(req.chat.id), req.from_user.id
    with MEM_LOCK:
        MEM["join_requests"].add((uid, cid))
        MEM["sub_ttl"].pop(uid, None)


@bot.chat_member_handler()
def handle_chat_member_update(update: types.ChatMemberUpdated):
    cid, uid = str(update.chat.id), update.new_chat_member.user.id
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
        FAST_POOL.submit(maybe_send_popup_ad, message.chat.id, uid)
    return True


def sub_gate_cb(call: types.CallbackQuery) -> bool:
    uid = call.from_user.id
    if call.message.chat.type == "private":
        not_sub = check_subscription_fast(call.from_user)
        if not_sub:
            bot.answer_callback_query(call.id, t(uid, "sub_not_yet"), show_alert=True)
            return False
    return True


# ==========================================
# 8. STATISTIKA VA EXCEL
# ==========================================
def get_detailed_stats():
    now = time.time()
    with MEM_LOCK:
        users = list(MEM["users"].values())
        total_priv = sum(1 for u in users if u["chat_type"] == "private")
        left_priv = sum(1 for u in users if u["chat_type"] == "private" and u["is_left"] == 1)
        banned_cnt = sum(1 for u in users if u["is_banned"] == 1)
        total_grp = sum(1 for u in users if u["chat_type"] != "private")
        left_grp = sum(1 for u in users if u["chat_type"] != "private" and u["is_left"] == 1)
        priv = [u for u in users if u["chat_type"] == "private"]
        ad_views = sum(a["current_views"] for a in MEM["ads"].values())
        return {
            "total_priv": total_priv, "alive_priv": total_priv - left_priv, "left_priv": left_priv, "banned_cnt": banned_cnt,
            "total_grp": total_grp, "alive_grp": total_grp - left_grp, "left_grp": left_grp,
            "joined_24h": sum(1 for u in priv if now - u["joined_ts"] <= 86400),
            "joined_7d": sum(1 for u in priv if now - u["joined_ts"] <= 7 * 86400),
            "joined_30d": sum(1 for u in priv if now - u["joined_ts"] <= 30 * 86400),
            "active_24h": sum(1 for u in priv if now - u["last_active"] <= 86400),
            "active_7d": sum(1 for u in priv if now - u["last_active"] <= 7 * 86400),
            "active_30d": sum(1 for u in priv if now - u["last_active"] <= 30 * 86400),
            "total_reqs": MEM["total_reqs"], "cached": len(MEM["media_cache"]),
            "ad_views": ad_views, "total_subs": len(MEM["sub_logs"])
        }


def get_channel_live_report(cid: str, limit_logs: int = 12, include_users: bool = True):
    with MEM_LOCK:
        ch = MEM["channels"].get(cid)
        if not ch:
            return None
        logs = [l for l in reversed(MEM["sub_logs"]) if l["channel_id"] == cid][:limit_logs]
    shown, joined = ch["shown_count"], ch["current_count"]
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
        is_live = (ad["is_active"] == 1 and (ad["expires_at"] == 0 or now < ad["expires_at"])
                   and (ad["max_views"] == 0 or ad["current_views"] < ad["max_views"]))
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
        for label, key in [("Jami shaxsiy foydalanuvchilar", "total_priv"), ("Hozirda faol (tirik) foydalanuvchilar", "alive_priv"),
                           ("Chiqib ketgan / bloklagan foydalanuvchilar", "left_priv"), ("Admin bloklaganlar", "banned_cnt"),
                           ("Jami guruhlar", "total_grp"), ("Faol guruhlar", "alive_grp"), ("Chiqib ketgan guruhlar", "left_grp"),
                           ("Bugun (24s) qo'shilganlar", "joined_24h"), ("Shu hafta (7k) qo'shilganlar", "joined_7d"),
                           ("Shu oy (30k) qo'shilganlar", "joined_30d"), ("Bugun faol foydalanuvchilar", "active_24h"),
                           ("7 kunda faol foydalanuvchilar", "active_7d"), ("30 kunda faol foydalanuvchilar", "active_30d"),
                           ("Jami so'rovlar", "total_reqs"), ("Keshdagi fayllar", "cached")]:
            writer.writerow([label, st[key]])
        writer.writerow([])
        writer.writerow(["=== REKLAMALAR STATISTIKASI ==="])
        writer.writerow(["ID", "Turi", "Media", "Matn", "Havola", "Ko'rishlar", "Limit", "Holat"])
        for r in ads_list:
            writer.writerow([r["id"], r["ad_type"], r["media_type"], r["text"], r["url"], r["current_views"],
                             r["max_views"] if r["max_views"] > 0 else "Cheksiz", "Faol" if r["is_active"] == 1 else "Tugagan"])
        writer.writerow([])
        writer.writerow(["=== MAJBURIY OBUNA KANALLARI ==="])
        writer.writerow(["Kanal ID", "Nomi", "Turi", "Ko'rganlar", "Obuna bo'lganlar", "Limit", "Konversiya (%)"])
        for c in ch_list:
            shown = c["shown_count"]
            conv = round((c["current_count"] / shown) * 100, 2) if shown > 0 else 0
            writer.writerow([c["channel_id"], c["title"], c["channel_type"], shown, c["current_count"],
                             c["target_limit"] if c["target_limit"] > 0 else "Cheksiz", conv])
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
        writer.writerow([r["id"], r["ad_type"], r["text"], r["url"], r["current_views"],
                         r["max_views"] if r["max_views"] > 0 else "Cheksiz", "Faol" if r["is_active"] == 1 else "Tugagan"])
    elif scope.startswith("ch_"):
        c = next((x for x in ch_list if x["stat_token"] == scope), None)
        if not c:
            return None, None
        shown = c["shown_count"]
        conv = round((c["current_count"] / shown) * 100, 2) if shown > 0 else 0
        writer.writerow(["Kanal", "Turi", "Ko'rganlar", "Obuna bo'lganlar", "Limit", "Konversiya (%)"])
        writer.writerow([c["title"], c["channel_type"], shown, c["current_count"],
                         c["target_limit"] if c["target_limit"] > 0 else "Cheksiz", conv])
        writer.writerow([])
        writer.writerow(["User ID", "Ism", "Username", "Obuna vaqti"])
        for l in logs_list:
            if l["channel_id"] == c["channel_id"]:
                writer.writerow([l["user_id"], l["first_name"], l["username"], l["subscribed_at"]])
    else:
        return None, None

    bio = io.BytesIO(("\ufeff" + buf.getvalue()).encode("utf-8"))
    bio.name = f"statistika_{scope}_{time.strftime('%Y%m%d_%H%M')}.csv"
    return bio, bio.name


# ==========================================
# 9. REKLAMA TIZIMI
# ==========================================
def add_ad_db(ad_type: str, text: str, url: str = "", max_views: int = 0, hours: float = 0, is_fallback: int = 0,
              media_type: str = "text", media_file_id: str = ""):
    expires_at = (time.time() + hours * 3600) if hours > 0 else 0.0
    token = generate_stat_token("ad")
    clean_url = url.strip() if ad_type == "popup" else (normalize_tg_url(url) if url else "")
    with MEM_LOCK:
        ad_id = (max(MEM["ads"].keys()) + 1) if MEM["ads"] else 1
        MEM["ads"][ad_id] = {
            "id": ad_id, "ad_type": ad_type, "text": text, "url": clean_url,
            "media_type": media_type, "media_file_id": media_file_id,
            "max_views": max_views, "current_views": 0, "clicks": 0,
            "expires_at": expires_at, "is_fallback": is_fallback, "is_active": 1, "stat_token": token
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
        pool_ = [a for a in ads if a["ad_type"] == "popup"]
    else:
        primary = [a for a in ads if a["ad_type"] == ad_type and a["is_fallback"] == 0]
        fallback = [a for a in ads if a["ad_type"] != "popup" and (a["is_fallback"] == 1 or a["ad_type"] == ad_type)]
        pool_ = primary if primary else fallback
    if not pool_:
        return None
    chosen = random.choice(pool_)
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
        if now - MEM["popup_cd"].get(user_id, 0) < 900:
            return
    ad = pick_ad("popup")
    if not ad:
        return
    with MEM_LOCK:
        MEM["popup_cd"][user_id] = now
        if len(MEM["popup_cd"]) > 50_000:
            MEM["popup_cd"].clear()

    markup = parse_url_buttons_text(ad["url"])
    mtype, fid = ad.get("media_type", "text"), ad.get("media_file_id", "")
    caption_txt = ad["text"] if ad["text"] != "-" else None
    try:
        senders = {"photo": bot.send_photo, "video": bot.send_video, "animation": bot.send_animation,
                   "document": bot.send_document, "audio": bot.send_audio, "voice": bot.send_voice}
        if mtype in senders and fid:
            senders[mtype](chat_id, fid, caption=caption_txt, reply_markup=markup, parse_mode="HTML")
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
# 10. YORDAMCHI: POOLGA BERISH VA ANIMATSIYA
# ==========================================
def submit_job(fn, *args, **kwargs):
    def _run():
        try:
            fn(*args, **kwargs)
        except Exception as e:
            log(f"job {getattr(fn, '__name__', 'fn')}: {e!r}")
    JOB_POOL.submit(_run)


def safe_animate_percent(chat_id: int, msg_id: int, label: str, stop_event: threading.Event):
    pct = 25
    while not stop_event.wait(1.0):
        if pct < 90:
            pct = min(90, pct + 25)
            try:
                bot.edit_message_text(f"<b>{label} {pct}%</b>", chat_id, msg_id, parse_mode="HTML")
            except Exception:
                break


def _finish_100_and_delete(chat_id: int, msg_id: int, label: str, stop_ev: threading.Event):
    stop_ev.set()
    try:
        bot.delete_message(chat_id, msg_id)
    except Exception:
        pass


# ==========================================
# 11. MEDIA YUBORISH (0.1s RAM/Disk kesh)
# ==========================================
def send_audio_fast(chat_id: int, item: dict, user_id: int = None, reply_to_id: int = None):
    uid = user_id or chat_id
    url = item.get("url") or ""
    full_title = item.get("title") or ""
    raw_title = item.get("raw_title") or full_title
    performer = item.get("performer") or None
    dur_sec = int(item.get("dur_sec") or 0)
    cache_id = f"aud:{url}"
    final_caption = build_media_caption("", get_caption_ad_line()) or None

    def buttons(song_title: str):
        markup = types.InlineKeyboardMarkup()
        fav_key = f"fav_{uid}_{int(time.time() * 1000)}_{random.randint(10, 99)}"
        _lru_set(SEARCH_CACHE, fav_key, {"title": song_title, "url": url}, MAX_SESSION_CACHE)
        markup.add(
            types.InlineKeyboardButton(text=t(uid, "fav_add"), callback_data=f"fav_toggle:{fav_key}"),
            types.InlineKeyboardButton(text=t(uid, "share_inline_btn"), switch_inline_query=(song_title or "")[:60])
        )
        ad_btn = get_ad_button()
        if ad_btn:
            markup.add(ad_btn)
        return markup

    cached = get_cached_media(cache_id, full_title if item.get("source") != "extract_url" else "")
    if cached:
        file_id, _, ctitle = cached
        try:
            bot.send_audio(chat_id, file_id, title=(raw_title or ctitle)[:100], performer=performer,
                           duration=dur_sec or None, caption=final_caption, reply_markup=buttons(full_title or ctitle),
                           reply_to_message_id=reply_to_id, parse_mode="HTML")
            return
        except Exception as e:
            log(f"cached send: {str(e)[:80]}")

    disk_hit = cache_file_get(item_key(item))
    if disk_hit and os.path.exists(disk_hit["path"]):
        title = raw_title if raw_title and raw_title != "Audio MP3" else (disk_hit.get("title") or "Audio")
        perf = performer or disk_hit.get("performer") or None
        dur = dur_sec or int(disk_hit.get("dur") or 0) or None
        try:
            with open(disk_hit["path"], "rb") as f:
                sent = bot.send_audio(chat_id, f, title=title[:100], performer=perf[:60] if perf else None, duration=dur,
                                      caption=final_caption, reply_markup=buttons(full_title or title),
                                      reply_to_message_id=reply_to_id, parse_mode="HTML", timeout=120)
            if sent and sent.audio:
                save_cached_media(cache_id, sent.audio.file_id, "audio", full_title or title)
            return
        except Exception:
            pass

    label = t(uid, "loading")
    wait_msg = bot.send_message(chat_id, f"<b>{label} 25%</b>", parse_mode="HTML")
    stop_ev = threading.Event()
    threading.Thread(target=safe_animate_percent, args=(chat_id, wait_msg.message_id, label, stop_ev), daemon=True).start()

    try:
        res = fetch_audio(item)
    except Exception as e:
        log(f"fetch_audio: {e!r}")
        res = None

    if not res or not os.path.exists(res["path"]):
        stop_ev.set()
        try:
            bot.edit_message_text(t(uid, "dl_audio_err"), chat_id, wait_msg.message_id, parse_mode="HTML")
        except Exception:
            pass
        return

    title = raw_title if raw_title and raw_title != "Audio MP3" else (res.get("title") or "Audio")
    perf = performer or res.get("performer") or None
    dur = dur_sec or int(res.get("dur") or 0) or None
    try:
        with open(res["path"], "rb") as f:
            sent = bot.send_audio(chat_id, f, title=title[:100], performer=perf[:60] if perf else None, duration=dur,
                                  caption=final_caption, reply_markup=buttons(full_title or title),
                                  reply_to_message_id=reply_to_id, parse_mode="HTML", timeout=120)
        _finish_100_and_delete(chat_id, wait_msg.message_id, label, stop_ev)
        if sent and sent.audio:
            save_cached_media(cache_id, sent.audio.file_id, "audio", full_title or title)
    except Exception as e:
        log(f"send_audio: {str(e)[:120]}")
        stop_ev.set()
        try:
            bot.edit_message_text(t(uid, "dl_audio_err"), chat_id, wait_msg.message_id, parse_mode="HTML")
        except Exception:
            pass


def send_video_by_url(chat_id: int, url: str, user_id: int = None, reply_to_id: int = None):
    uid = user_id or chat_id
    cache_id = f"vid:{url}"
    cap_ad = get_caption_ad_line()

    cache_key = f"{chat_id}_{int(time.time() * 1000)}"
    _lru_set(SEARCH_CACHE, cache_key, url, MAX_SESSION_CACHE)
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(text=t(uid, "dl_mp3_btn"), callback_data=f"extract_mp3:{cache_key}"))
    ad_btn = get_ad_button()
    if ad_btn:
        markup.add(ad_btn)

    cached = get_cached_media(cache_id)
    if cached:
        file_id, media_type, title = cached
        try:
            if media_type == "photo":
                bot.send_photo(chat_id, file_id, caption=build_media_caption(f"🖼 <b>{esc(title)}</b>", cap_ad),
                               reply_to_message_id=reply_to_id, parse_mode="HTML")
            else:
                bot.send_video(chat_id, file_id, caption=build_media_caption(f"🎬 <b>{esc(title)}</b>", cap_ad),
                               reply_to_message_id=reply_to_id, reply_markup=markup, parse_mode="HTML")
            return
        except Exception as e:
            log(f"cached video send: {str(e)[:80]}")

    label = t(uid, "loading")
    wait_msg = bot.send_message(chat_id, f"<b>{label} 25%</b>", reply_to_message_id=reply_to_id, parse_mode="HTML")
    stop_ev = threading.Event()
    threading.Thread(target=safe_animate_percent, args=(chat_id, wait_msg.message_id, label, stop_ev), daemon=True).start()

    try:
        res = obtain_video(url)
    except Exception as e:
        log(f"obtain_video: {e!r}")
        res = None

    if not res or not os.path.exists(res["path"]):
        stop_ev.set()
        try:
            bot.edit_message_text(t(uid, "dl_video_err"), chat_id, wait_msg.message_id, parse_mode="HTML")
        except Exception:
            pass
        return

    path, kind, title = res["path"], res.get("kind") or "video", (res.get("title") or "Media")[:200]
    try:
        with open(path, "rb") as f:
            if kind == "photo":
                sent = bot.send_photo(chat_id, f, caption=build_media_caption(f"🖼 <b>{esc(title)}</b>", cap_ad),
                                      reply_to_message_id=reply_to_id, parse_mode="HTML", timeout=120)
                fid = sent.photo[-1].file_id if sent and sent.photo else None
            elif kind == "video":
                sent = bot.send_video(chat_id, f, caption=build_media_caption(f"🎬 <b>{esc(title)}</b>", cap_ad),
                                      reply_to_message_id=reply_to_id, reply_markup=markup, supports_streaming=True,
                                      parse_mode="HTML", timeout=150)
                fid = sent.video.file_id if sent and sent.video else None
            else:
                sent = bot.send_document(chat_id, f, caption=build_media_caption(f"📎 <b>{esc(title)}</b>", cap_ad),
                                         reply_to_message_id=reply_to_id, parse_mode="HTML", timeout=150)
                fid = None
        _finish_100_and_delete(chat_id, wait_msg.message_id, label, stop_ev)
        if fid:
            save_cached_media(cache_id, fid, "photo" if kind == "photo" else "video", title)
    except Exception as e:
        log(f"send video: {str(e)[:120]}")
        stop_ev.set()
        try:
            bot.edit_message_text(t(uid, "dl_video_err"), chat_id, wait_msg.message_id, parse_mode="HTML")
        except Exception:
            pass
    finally:
        safe_remove(path)


# ==========================================
# 12. /START, /LANG, /TOP, /FAV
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


def get_commands_for_lang(lang: str):
    if lang == "ru":
        return [types.BotCommand("start", "🚀 Запустить бота | Start"), types.BotCommand("top", "🔥 Популярные песни | ТОП"),
                types.BotCommand("fav", "❤️ Избранная музыка | Favorites"), types.BotCommand("lang", "🌐 Сменить язык | Til / Language")]
    if lang == "en":
        return [types.BotCommand("start", "🚀 Start the bot | Boshlash"), types.BotCommand("top", "🔥 Trending songs | TOP"),
                types.BotCommand("fav", "❤️ Favorite songs | Sevimlilar"), types.BotCommand("lang", "🌐 Change language | Til / Язык")]
    return [types.BotCommand("start", "🚀 Botni ishga tushirish | Start"), types.BotCommand("top", "🔥 Eng mashhur qo'shiqlar | TOP"),
            types.BotCommand("fav", "❤️ Sevimli musiqalarim | Favorites"), types.BotCommand("lang", "🌐 Tilni o'zgartirish | Язык / Language")]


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
    parts = (message.text or "").split(maxsplit=1)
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
        combined, seen, futs = [], set(), []
        for q in c_info.get("queries", [])[:4]:
            futs.append(FAST_POOL.submit(_src_hitmotop_host, HITMOTOP_HOSTS[0], q, 10))
            futs.append(FAST_POOL.submit(_src_hitmotop_host, HITMOTOP_HOSTS[1], q, 10))
            futs.append(FAST_POOL.submit(_src_mp3party, q, 8))
            futs.append(FAST_POOL.submit(_src_drivemusic, q, 8))
            futs.append(FAST_POOL.submit(_src_soundcloud, q, 8))
            futs.append(FAST_POOL.submit(_src_itunes, q, "UZ" if country_code == "uz" else "US", 10))
        try:
            for fut in as_completed(futs, timeout=2.5):
                try:
                    for it in (fut.result() or []):
                        k = phon_key(it["title"])[:60]
                        if k and k not in seen:
                            seen.add(k)
                            combined.append(it)
                except Exception:
                    continue
        except FutTimeout:
            pass
        combined.sort(key=lambda x: SRC_BONUS.get(x.get("source"), 0), reverse=True)
        final_list = combined[:30]
        if final_list:
            TOP_COUNTRY_CACHE[country_code] = {"ts": time.time(), "entries": final_list}
        elif cached and cached["entries"]:
            return cached["entries"]
        return final_list


def build_search_page(user_id: int, page: int = 0):
    data = SEARCH_CACHE.get(f"srch_{user_id}")
    if not data:
        return None, None
    query, entries = data["query"], data["entries"]
    mode = data.get("mode", "search")
    active_country = data.get("country", "uz")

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
    markup.add(*[types.InlineKeyboardButton(text=str(i + 1), callback_data=f"pick:{page}:{i}") for i in range(len(chunk))])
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


def open_top_for_country(chat_id: int, user_id: int, country_code: str = "uz", edit_msg_id: int = None):
    c_info = get_country_info(country_code)
    lang = get_user_lang(user_id)
    c_name = c_info.get(f"name_{lang}", c_info["name_uz"])
    entries = get_country_top_songs(country_code)
    if not entries:
        bot.send_message(chat_id, t(user_id, "search_not_found"), parse_mode="HTML")
        return
    header_title = t(user_id, "top_header", flag=c_info["flag"], country=c_name)
    _lru_set(SEARCH_CACHE, f"srch_{user_id}", {"query": header_title, "entries": entries, "mode": "top", "country": country_code}, MAX_SESSION_CACHE)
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
    if not sub_gate_cb(call):
        return
    bot.answer_callback_query(call.id)
    open_top_for_country(call.message.chat.id, call.from_user.id, country_code=call.data.split(":", 1)[1],
                         edit_msg_id=call.message.message_id)


@bot.message_handler(commands=["fav"])
def fav_cmd(message: types.Message):
    if not gate_user(message):
        return
    uid = message.from_user.id
    favs = get_user_favorites(uid)
    if not favs:
        bot.send_message(message.chat.id, t(uid, "fav_empty"), parse_mode="HTML")
        return
    _lru_set(SEARCH_CACHE, f"srch_{uid}", {"query": t(uid, "fav_title"), "entries": favs, "mode": "fav"}, MAX_SESSION_CACHE)
    text, markup = build_search_page(uid, page=0)
    bot.send_message(message.chat.id, text, reply_markup=markup, parse_mode="HTML")


@bot.callback_query_handler(func=lambda call: call.data.startswith("fav_toggle:"))
def fav_toggle_cb(call: types.CallbackQuery):
    uid = call.from_user.id
    if not sub_gate_cb(call):
        return
    item = SEARCH_CACHE.get(call.data.split(":", 1)[1])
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
        bot.answer_callback_query(call.id, "✅")
        bot.send_message(call.message.chat.id, t(uid, "sub_ok"), parse_mode="HTML")


# ==========================================
# 13. DIAGNOSTIKA (/diag — faqat admin)
# ==========================================
def run_diag(chat_id: int):
    m = bot.send_message(chat_id, "🔬 <b>Diagnostika boshlandi... (~20s)</b>", parse_mode="HTML")

    def timed(fn):
        t0 = time.time()
        try:
            ok = bool(fn())
            err = ""
        except Exception as e:
            ok, err = False, str(e)[:50]
        return ok, int((time.time() - t0) * 1000), err

    search_tests = [
        ("Hitmotop UZ", lambda: _src_hitmotop_host(HITMOTOP_HOSTS[0], "shahzoda", 5)),
        ("Hitmotop RU", lambda: _src_hitmotop_host(HITMOTOP_HOSTS[1], "shahzoda", 5)),
        ("MP3Party", lambda: _src_mp3party("shahzoda", 5)),
        ("Sefon", lambda: _src_sefon("shahzoda", 5)),
        ("DriveMusic", lambda: _src_drivemusic("shahzoda", 5)),
        ("Zaycev.net", lambda: _src_zaycev("shahzoda", 5)),
        ("Muzmo.cc", lambda: _src_muzmo("shahzoda", 5)),
        ("Vmuzike", lambda: _src_vmuzike("shahzoda", 5)),
        ("Audius", lambda: _src_audius("shahzoda", 5)),
        ("SoundCloud", lambda: _src_soundcloud("shahzoda", 5)),
        ("YouTube", lambda: _src_yt_flat("shahzoda", 5)),
    ]
    yt_test = "https://www.youtube.com/watch?v=jNQXAC9IVRw"

    def t_direct():
        for f_, a_ in ((_src_hitmotop_host, (HITMOTOP_HOSTS[0], "shahzoda", 3)), (_src_sefon, ("shahzoda", 3)),
                       (_src_mp3party, ("shahzoda", 3)), (_src_drivemusic, ("shahzoda", 3))):
            items = f_(*a_)
            if items:
                r = dl_direct(items[0])
                if r:
                    safe_remove(r["path"])
                    return True
        return False

    def t_sc():
        for e in _src_soundcloud("shahzoda", 3)[:2]:
            r = ytdlp_fetch(e["url"], "audio", 45)
            if r:
                safe_remove(r["path"])
                return True
        return False

    def t_yt():
        r = ytdlp_fetch(yt_test, "audio")
        if r:
            safe_remove(r["path"])
        return bool(r)

    def t_piped():
        r = dl_piped_audio(yt_test)
        if r:
            safe_remove(r["path"])
        return bool(r)

    dl_tests = [("Direct MP3 yuklash", t_direct), ("SoundCloud yuklash", t_sc),
                ("YouTube yuklash (yt-dlp)", t_yt), ("YouTube (Piped zaxira)", t_piped)]

    s_futs = [(n, STAGE_POOL.submit(timed, f)) for n, f in search_tests]
    d_futs = [(n, STAGE_POOL.submit(timed, f)) for n, f in dl_tests]

    def fmt(name, fut, wait):
        try:
            ok, ms, err = fut.result(timeout=wait)
        except Exception:
            return f"⏱ {name}: timeout"
        return f"{'✅' if ok else '❌'} {name}: {ms}ms" + (f" ({esc(err)})" if err else "")

    lines = ["🔬 <b>Diagnostika natijasi</b>\n", "<b>🔎 Qidiruv manbalari:</b>"]
    lines += [fmt(n, f, 25) for n, f in s_futs]
    lines.append("\n<b>⬇️ Yuklash:</b>")
    lines += [fmt(n, f, 70) for n, f in d_futs]

    ram = ""
    if resource:
        try:
            ram = f"{resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024} MB (peak)"
        except Exception:
            ram = "?"
    with FILE_CACHE_LOCK:
        fc_mb = sum(v["size"] for v in FILE_CACHE.values()) // (1024 * 1024)
        fc_n = len(FILE_CACHE)
    lines += [
        "\n<b>⚙️ Muhit:</b>",
        f"curl_cffi (Chrome): {'✅ Faol' if HAS_CFFI else '❌ Yo`q'}",
        f"RAM: {ram}",
        f"Disk keshi: {fc_n} ta / {fc_mb} MB (limit {FILE_CACHE_MAX // (1024 * 1024)} MB)",
        f"PUBLIC_URL: {'✅ ' + esc(PUBLIC_URL) if PUBLIC_URL else '❌ yo`q'}",
        f"Proxy UZ/US/EU: {'✅' if PROXY_UZ else '—'} / {'✅' if PROXY_US else '—'} / {'✅' if PROXY_EU else '—'}",
        f"ffmpeg: {'✅' if os.path.exists(FFMPEG_BIN) else '❌'} | yt-dlp: {esc(getattr(yt_dlp.version, '__version__', '?'))}",
    ]
    if ERRLOG:
        lines.append("\n<b>🧾 Oxirgi xatolar:</b>")
        lines += [f"<code>{esc(l[:150])}</code>" for l in list(ERRLOG)[-7:]]
    try:
        bot.edit_message_text("\n".join(lines)[:4000], chat_id, m.message_id, parse_mode="HTML")
    except Exception as e:
        log(f"diag edit: {e}")


@bot.message_handler(commands=["diag"])
def diag_cmd(message: types.Message):
    if not is_admin(message.from_user.id):
        return
    submit_job(run_diag, message.chat.id)


# ==========================================
# 14. ADMIN PANEL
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
        types.InlineKeyboardButton(text="🔄 Supabase Sync", callback_data="adm:force_sync"),
        types.InlineKeyboardButton(text="🔬 Diagnostika", callback_data="adm:diag")
    )
    return markup


def get_admin_dashboard_text():
    st = get_detailed_stats()
    tag_txt = "Ko'rinadi (@bot)" if is_show_bot_tag() else "Yashirilgan"
    return (
        f"👑 <b>Boshqaruv Paneli (RAM + Supabase)</b>\n\n"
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


@bot.callback_query_handler(func=lambda call: call.data.startswith("adm:") and is_admin(call.from_user.id))
def admin_callbacks(call: types.CallbackQuery):
    global BROADCAST_STOP
    uid = call.from_user.id
    action = call.data.split(":")[1]
    bot_username = get_bot_username()
    cid_, mid_ = call.message.chat.id, call.message.message_id

    if action == "back":
        ADMIN_STATE.pop(uid, None)
        bot.edit_message_text(get_admin_dashboard_text(), cid_, mid_, reply_markup=admin_main_keyboard(), parse_mode="HTML")

    elif action == "toggle_tag":
        state = toggle_show_bot_tag()
        bot.answer_callback_query(call.id, f"🏷 Media tagida bot nomi: {'✅ Yoqildi' if state else '❌ O`chirildi'}")
        bot.edit_message_text(get_admin_dashboard_text(), cid_, mid_, reply_markup=admin_main_keyboard(), parse_mode="HTML")

    elif action == "force_sync":
        submit_job(flush_sync_queue_to_supabase)
        bot.answer_callback_query(call.id, "✅ RAM ma'lumotlari Supabase'ga sinxronlandi!", show_alert=True)

    elif action == "diag":
        bot.answer_callback_query(call.id, "🔬 Boshlandi...")
        submit_job(run_diag, cid_)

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
        markup.add(types.InlineKeyboardButton(text="🔄 Yangilash", callback_data="adm:stats"),
                   types.InlineKeyboardButton(text="📥 Excel Hisobot", callback_data="export_xl:all"))
        markup.add(types.InlineKeyboardButton(text="🔙 Orqaga", callback_data="adm:back"))
        try:
            bot.edit_message_text(text, cid_, mid_, reply_markup=markup, parse_mode="HTML")
        except Exception:
            pass
        bot.answer_callback_query(call.id)

    elif action == "channels":
        ADMIN_STATE.pop(uid, None)
        channels = get_channels_ram()
        type_names = {"public": "Ommaviy", "group": "Guruh", "private": "Maxfiy", "request": "Zayavkali"}
        lines = []
        for ch in channels:
            lim_txt = f"{ch['current_count']}/{ch['target_limit']}" if ch["target_limit"] > 0 else f"{ch['current_count']}/∞"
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
            cid = ch["channel_id"]
            markup.add(
                types.InlineKeyboardButton(text=f"📡 Statistika / Kim o'tdi: {ch['title']}", callback_data=f"adm_ch_logs:{cid}"),
                types.InlineKeyboardButton(text=f"🗑 O'chirish: {ch['title']} ({ch['current_count']}/{ch['target_limit'] if ch['target_limit'] > 0 else '∞'})", callback_data=f"adm_del_ch:{cid}")
            )
        markup.add(types.InlineKeyboardButton(text="🔙 Orqaga", callback_data="adm:back"))
        bot.edit_message_text(f"📢 <b>Majburiy Obuna Kanallari / Guruhlari:</b>\n\n{ch_text}", cid_, mid_, reply_markup=markup, parse_mode="HTML")

    elif action == "choose_ch_type":
        markup = types.InlineKeyboardMarkup(row_width=1)
        markup.add(
            types.InlineKeyboardButton(text="📢 Ommaviy kanal (@username)", callback_data="adm_chtype:public"),
            types.InlineKeyboardButton(text="👥 Ommaviy / Maxfiy guruh", callback_data="adm_chtype:group"),
            types.InlineKeyboardButton(text="🔒 Maxfiy kanal (Oddiy link)", callback_data="adm_chtype:private"),
            types.InlineKeyboardButton(text="📩 Zayavkali maxfiy kanal (So'rov bilan)", callback_data="adm_chtype:request"),
            types.InlineKeyboardButton(text="🔙 Orqaga", callback_data="adm:channels")
        )
        bot.edit_message_text("📌 <b>Kanal yoki guruh turini tanlang:</b>", cid_, mid_, reply_markup=markup, parse_mode="HTML")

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
        bot.edit_message_text(f"📣 <b>Reklamalar va Statistika:</b>\n\n{ad_list_txt}", cid_, mid_, reply_markup=markup, parse_mode="HTML")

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
        bot.edit_message_text(f"👮‍♂️ <b>Adminlar:</b>\n\n{adm_text}", cid_, mid_, reply_markup=markup, parse_mode="HTML")

    elif action == "add_admin" and uid == SUPER_ADMIN_ID:
        ADMIN_STATE[uid] = {"step": "wait_new_admin"}
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton(text="❌ Bekor qilish", callback_data="adm:admins"))
        bot.edit_message_text("➕ Yangi adminning <b>ID</b> raqamini, <code>@username</code> ini yuboring yoki undan xabar forward qiling:", cid_, mid_, reply_markup=markup, parse_mode="HTML")

    elif action == "broadcast":
        ADMIN_STATE[uid] = {"step": "wait_broadcast_post"}
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton(text="❌ Bekor qilish", callback_data="adm:back"))
        bot.edit_message_text(
            "📨 <b>Universal Rassilka (1-qadam):</b>\n\n"
            "Barcha faol foydalanuvchilar va guruhlarga yuboriladigan <b>istalgan postni</b> tashlang:\n"
            "<i>(Matn, Rasm, Video, GIF, Audio, Ovoz, Stiker, Dumaloq video, Fayl yoki Forward xabar)</i>",
            cid_, mid_, reply_markup=markup, parse_mode="HTML")

    elif action == "stop_broadcast":
        BROADCAST_STOP = True
        bot.answer_callback_query(call.id, "🛑 To'xtatilmoqda...")

    elif action == "ban_menu":
        ADMIN_STATE[uid] = {"step": "wait_ban_id"}
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton(text="🔙 Orqaga", callback_data="adm:back"))
        bot.edit_message_text("👤 Foydalanuvchi <b>Telegram ID</b> si yoki <code>@username</code> ini yuboring:", cid_, mid_, reply_markup=markup, parse_mode="HTML")

    elif action == "clear_cache":
        with MEM_LOCK:
            MEM["media_cache"].clear()
            MEM["title_cache"].clear()
            MEM["sub_ttl"].clear()
            SYNC_QUEUE["media_cache"].clear()
        with FILE_CACHE_LOCK:
            FILE_CACHE.clear()
        shutil.rmtree("downloads/pre", ignore_errors=True)
        os.makedirs("downloads/pre", exist_ok=True)
        TOP_COUNTRY_CACHE.clear()
        QUERY_RESULT_CACHE.clear()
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
        call.message.chat.id, call.message.message_id, reply_markup=markup, parse_mode="HTML")


@bot.callback_query_handler(func=lambda call: call.data.startswith("adm_del_ad:") and is_admin(call.from_user.id))
def adm_del_ad_cb(call: types.CallbackQuery):
    delete_ad_db(int(call.data.split(":")[1]))
    bot.answer_callback_query(call.id, "🗑 Reklama o'chirildi!")
    call.data = "adm:ads"
    admin_callbacks(call)


@bot.callback_query_handler(func=lambda call: call.data.startswith("adm_chtype:") and is_admin(call.from_user.id))
def adm_chtype_cb(call: types.CallbackQuery):
    ADMIN_STATE[call.from_user.id] = {"step": "wait_ch_id", "ch_type": call.data.split(":")[1]}
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(text="❌ Bekor qilish", callback_data="adm:channels"))
    bot.edit_message_text("1️⃣ Kanal/guruh <b>ID</b> si yoki <code>@username</code> ni yuboring (yoki kanaldan post forward qiling):",
                          call.message.chat.id, call.message.message_id, reply_markup=markup, parse_mode="HTML")


@bot.callback_query_handler(func=lambda call: call.data.startswith("adm_del_ch:") and is_admin(call.from_user.id))
def admin_del_ch_cb(call: types.CallbackQuery):
    remove_channel(call.data.split(":", 1)[1])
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
            copied = bot.copy_message(chat_id=target_uid, from_chat_id=from_chat_id, message_id=message_id, reply_markup=reply_markup)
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
                bot.edit_message_text(f"📨 <b>{i + 1} / {len(targets)}</b> | ✅ <b>{sent}</b> | ❌ <b>{failed}</b>",
                                      admin_chat_id, status_msg.message_id, reply_markup=stop_kb, parse_mode="HTML")
            except Exception:
                pass
    try:
        bot.edit_message_text(f"✅ <b>Rassilka yakunlandi!</b>\n\n📤 Yetib bordi: <b>{sent}</b>\n🚫 Bloklagan / Chiqib ketgan: <b>{failed}</b>",
                              admin_chat_id, status_msg.message_id, parse_mode="HTML")
    except Exception:
        pass


@bot.callback_query_handler(func=lambda call: call.data.startswith("bc_run:") and is_admin(call.from_user.id))
def bc_run_cb(call: types.CallbackQuery):
    st = ADMIN_STATE.pop(call.from_user.id, None)
    if not st or "msg_id" not in st:
        bot.answer_callback_query(call.id, "❌ Ma'lumot eskirgan.", show_alert=True)
        return
    pin_flag = (call.data.split(":")[1] == "pin")
    bot.answer_callback_query(call.id, "🚀 Rassilka boshlandi!")
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass
    threading.Thread(target=execute_broadcast_worker,
                     args=(call.message.chat.id, st["from_chat"], st["msg_id"], st.get("markup"), pin_flag), daemon=True).start()


@bot.message_handler(func=lambda m: is_admin(m.from_user.id) and ADMIN_STATE.get(m.from_user.id) is not None,
                     content_types=["text", "photo", "video", "audio", "document", "voice", "animation", "sticker", "video_note"])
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
        bot.reply_to(message,
                     f"✅ Kanal qo'shildi! Limit: <b>{limit if limit > 0 else 'Cheksiz'}</b>\n"
                     f"🔗 Mijoz uchun Real-Time statistika havolasi:\n<code>{esc(client_link)}</code>",
                     reply_markup=admin_main_keyboard(), parse_mode="HTML")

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
        bot.reply_to(message, "2️⃣ <b>Tugmalarni yuboring</b> (har bir qatorga <code>Tugma nomi - https://havola</code> ko'rinishida; tugmasiz bo'lsa <code>-</code> yuboring):", parse_mode="HTML")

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
        st.update({"max_views": int(message.text.strip()) if message.text.strip().isdigit() else 0, "step": "wait_ad_hours"})
        bot.reply_to(message, "4️⃣ <b>Amal qilish muddati (soatda)</b> ni kiriting (masalan <code>24</code> yoki <code>72</code>, cheksiz uchun <code>0</code>):", parse_mode="HTML")

    elif step == "wait_ad_hours" and message.text:
        try:
            hours = float(message.text.strip())
        except ValueError:
            hours = 0.0
        token = add_ad_db(st["ad_type"], st["ad_text"], st["ad_url"], st["max_views"], hours,
                          st.get("is_fallback", 0), st.get("media_type", "text"), st.get("media_file_id", ""))
        ADMIN_STATE.pop(uid, None)
        client_link = f"https://t.me/{bot_username}?start=stat_{token}"
        bot.reply_to(message,
                     f"✅ <b>Reklama saqlandi!</b>\n\n"
                     f"🔗 <b>Mijoz uchun Real-Time statistika havolasi:</b>\n<code>{esc(client_link)}</code>\n\n"
                     f"<i>Ushbu havolani reklama beruvchiga yuboring — u istalgan vaqt reklama natijalarini jonli kuzata oladi.</i>",
                     reply_markup=admin_main_keyboard(), parse_mode="HTML")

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
                            new_id, new_name = u_id, f"@{uname_clean}"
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
        bot.reply_to(message,
                     "2️⃣ <b>Post ostiga URL tugmalar qo'shasizmi?</b>\n\n"
                     "Har bir qatorga <code>Tugma nomi - https://havola</code> yozib yuboring.\n"
                     "Agar tugma kerak bo'lmasa <code>-</code> yuboring:", parse_mode="HTML")

    elif step == "wait_broadcast_buttons" and message.text:
        st["markup"] = parse_url_buttons_text(message.text)
        st["step"] = "wait_broadcast_confirm"
        confirm_kb = types.InlineKeyboardMarkup(row_width=1)
        confirm_kb.add(
            types.InlineKeyboardButton(text="🚀 Oddiy yuborish (Hozir boshlash)", callback_data="bc_run:normal"),
            types.InlineKeyboardButton(text="📌 Yuborish + Chatda Pin (Qadab qo'yish)", callback_data="bc_run:pin"),
            types.InlineKeyboardButton(text="❌ Bekor qilish", callback_data="adm:back")
        )
        bot.reply_to(message, f"3️⃣ <b>Tayyor!</b> Jami <b>{len(get_all_targets())}</b> ta faol auditoriyaga yuborish usulini tanlang:",
                     reply_markup=confirm_kb, parse_mode="HTML")


# ==========================================
# 15. HAVOLA, SHAZAM, QIDIRUV
# ==========================================
URL_HINT = r'(https?://|www\.|youtu\.be/|youtube\.com/|instagram\.com/|tiktok\.com/|vm\.tiktok\.com/|vt\.tiktok\.com/|facebook\.com/|fb\.watch/|pin\.it/|pinterest\.com/|threads\.net/|t\.me/|snapchat\.com/|likee\.video/)'


@bot.message_handler(func=lambda m: bool(m.text and re.search(URL_HINT, m.text, re.I)))
def handle_url(message: types.Message):
    if not gate_user(message):
        return
    m_url = re.search(r'(https?://[^\s]+|(?:www\.|youtu\.be/|youtube\.com/|instagram\.com/|tiktok\.com/|vm\.tiktok\.com/|vt\.tiktok\.com/|facebook\.com/|fb\.watch/|pin\.it/|pinterest\.com/|threads\.net/|t\.me/|snapchat\.com/|likee\.video/)[^\s]+)', message.text, re.I)
    if m_url:
        raw_u = m_url.group(0).strip()
        if not raw_u.lower().startswith("http"):
            raw_u = "https://" + raw_u
        submit_job(send_video_by_url, message.chat.id, raw_u, message.from_user.id, message.message_id)


@bot.callback_query_handler(func=lambda call: call.data.startswith("extract_mp3:"))
def extract_mp3_cb(call: types.CallbackQuery):
    uid = call.from_user.id
    if not sub_gate_cb(call):
        return
    url = SEARCH_CACHE.get(call.data.split(":", 1)[1])
    if not url:
        bot.answer_callback_query(call.id, t(uid, "expired"), show_alert=True)
        return
    bot.answer_callback_query(call.id, "🎵")
    submit_job(send_audio_fast, call.message.chat.id,
               {"url": url, "title": "", "raw_title": "", "performer": "", "dur_sec": 0, "source": "extract_url"}, uid)


async def recognize_audio(file_path: str):
    return await Shazam().recognize(file_path)


def _shazam_job(message: types.Message):
    uid = message.from_user.id
    wait_m = bot.reply_to(message, t(uid, "shazam_wait"), parse_mode="HTML")
    file_id = (message.voice.file_id if message.voice else message.audio.file_id if message.audio else
               message.video.file_id if message.video else message.video_note.file_id)
    temp_file = f"downloads/shazam_{uid}_{message.message_id}.ogg"
    try:
        file_info = bot.get_file(file_id)
        with open(temp_file, "wb") as f:
            f.write(bot.download_file(file_info.file_path))
        out = asyncio.run(recognize_audio(temp_file))
        track = out.get("track")
        if track:
            title = track.get("title", "Noma'lum")
            subtitle = track.get("subtitle", "Ijrochi")
            full_track_name = f"{subtitle} - {title}"
            try:
                bot.edit_message_text(t(uid, "shazam_found", artist=esc(subtitle), title=esc(title)),
                                      message.chat.id, wait_m.message_id, parse_mode="HTML")
            except Exception:
                pass
            hits = search_music(full_track_name)
            chosen = hits[0] if hits else {"url": f"meta://{full_track_name}", "title": full_track_name, "raw_title": title,
                                           "performer": subtitle, "dur_sec": 0, "source": "meta"}
            send_audio_fast(message.chat.id, chosen, uid, message.message_id)
            try:
                bot.delete_message(message.chat.id, wait_m.message_id)
            except Exception:
                pass
        else:
            bot.edit_message_text(t(uid, "shazam_not_found"), message.chat.id, wait_m.message_id, parse_mode="HTML")
    except Exception as e:
        log(f"shazam: {str(e)[:120]}")
        try:
            bot.edit_message_text(t(uid, "shazam_not_found"), message.chat.id, wait_m.message_id, parse_mode="HTML")
        except Exception:
            pass
    finally:
        safe_remove(temp_file)


@bot.message_handler(content_types=["voice", "audio", "video", "video_note"])
def handle_shazam(message: types.Message):
    if not gate_user(message):
        return
    submit_job(_shazam_job, message)


@bot.message_handler(func=lambda m: m.text and not m.text.startswith("/"))
def handle_text_search(message: types.Message):
    if message.chat.type != "private":
        return
    if not gate_user(message):
        return
    uid = message.from_user.id
    try:
        entries = search_music(message.text.strip())
        if not entries:
            bot.reply_to(message, t(uid, "search_not_found"), parse_mode="HTML")
            return
        _lru_set(SEARCH_CACHE, f"srch_{uid}", {"query": message.text.strip(), "entries": entries, "mode": "search"}, MAX_SESSION_CACHE)
        text, markup = build_search_page(uid, page=0)
        bot.reply_to(message, text, reply_markup=markup, parse_mode="HTML")
        prefetch_top_results(entries)
    except Exception as e:
        log(f"text search: {e!r}")
        bot.reply_to(message, t(uid, "search_err"), parse_mode="HTML")


@bot.callback_query_handler(func=lambda call: call.data.startswith("srch_page:"))
def srch_page_cb(call: types.CallbackQuery):
    if not sub_gate_cb(call):
        return
    text, markup = build_search_page(call.from_user.id, page=int(call.data.split(":")[1]))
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
    if not sub_gate_cb(call):
        return
    parts = call.data.split(":")
    page, idx = int(parts[1]), int(parts[2])
    data = SEARCH_CACHE.get(f"srch_{uid}")
    if not data:
        bot.answer_callback_query(call.id, t(uid, "expired"), show_alert=True)
        return
    real_idx = page * 10 + idx
    if real_idx >= len(data["entries"]):
        bot.answer_callback_query(call.id)
        return
    bot.answer_callback_query(call.id, "🎵")
    submit_job(send_audio_fast, call.message.chat.id, data["entries"][real_idx], uid)


# ==========================================
# 16. INLINE REJIM (audio bevosita shu servisdan: /a/...)
# ==========================================
SECRET = hashlib.sha256(("tarona:" + BOT_TOKEN).encode()).digest()


def sign_payload(p: str) -> str:
    return hmac.new(SECRET, p.encode(), hashlib.sha256).hexdigest()[:20]


def make_inline_url(item: dict) -> str:
    d = {"u": item["url"], "t": (item.get("title") or "")[:120], "r": (item.get("raw_title") or "")[:80],
         "p": (item.get("performer") or "")[:60], "s": item.get("source") or "", "d": int(item.get("dur_sec") or 0)}
    payload = base64.urlsafe_b64encode(json.dumps(d, separators=(",", ":"), ensure_ascii=False).encode()).decode().rstrip("=")
    return f"{PUBLIC_URL}/a/{payload}.{sign_payload(payload)}.mp3"


@bot.inline_handler(func=lambda query: True)
def inline_music_search(inline_query: types.InlineQuery):
    uid = inline_query.from_user.id
    register_chat(uid, "private", getattr(inline_query.from_user, "username", ""))
    if is_user_banned(uid):
        return
    q = (inline_query.query or "").strip()
    bot_username = get_bot_username()
    final_caption = build_media_caption("", get_caption_ad_line()) or f"📥 @{esc(bot_username)}"
    entries = get_country_top_songs("uz")[:10] if not q else search_music(q)[:10]

    results = []
    for item in entries:
        url, title = item["url"], item["title"]
        raw_title = item.get("raw_title") or title
        performer = item.get("performer") or None
        dur_sec = int(item.get("dur_sec") or 0)
        markup = types.InlineKeyboardMarkup()
        markup.add(types.InlineKeyboardButton(text=f"🔎 @{bot_username}", switch_inline_query=" "))
        ad_btn = get_ad_button()
        if ad_btn:
            markup.add(ad_btn)
        cached = get_cached_media(f"aud:{url}", title)
        if cached:
            results.append(types.InlineQueryResultCachedAudio(
                id=f"c_{secrets.token_hex(6)}", audio_file_id=cached[0], caption=final_caption,
                parse_mode="HTML", reply_markup=markup))
            continue
        if PUBLIC_URL:
            audio_url = make_inline_url(item)
        elif item.get("source") in ("direct", "audius") and url.startswith("http"):
            audio_url = url
        else:
            continue
        results.append(types.InlineQueryResultAudio(
            id=f"a_{secrets.token_hex(6)}", audio_url=audio_url, title=raw_title[:80],
            performer=performer[:60] if performer else None, audio_duration=dur_sec if dur_sec > 0 else None,
            caption=final_caption, parse_mode="HTML", reply_markup=markup))
    try:
        bot.answer_inline_query(inline_query.id, results, cache_time=20, is_personal=True,
                                switch_pm_text="🎙 Ovoz orqali qidirish (Shazam)", switch_pm_parameter="shazam")
    except Exception as e:
        log(f"inline answer: {str(e)[:100]}")


# ==========================================
# 17. WEB SERVER (health-check + inline audio proksi)
# ==========================================
class WebHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 120

    def log_message(self, fmt, *args):
        return

    def _plain(self, code: int, body: bytes, head: bool = False):
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if not head:
            self.wfile.write(body)
        self.close_connection = True

    def do_HEAD(self):
        self._route(True)

    def do_GET(self):
        self._route(False)

    def _route(self, head: bool):
        try:
            path = self.path.split("?")[0]
            if path.startswith("/a/"):
                self._serve_audio(path[3:], head)
            else:
                self._plain(200, b"OK - Tarona Bot v3.3", head)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            log(f"web: {e!r}")

    def _serve_audio(self, name: str, head: bool):
        try:
            base = name[:-4] if name.endswith(".mp3") else name
            payload, sig = base.rsplit(".", 1)
            if not hmac.compare_digest(sig, sign_payload(payload)):
                return self._plain(403, b"forbidden", head)
            d = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)).decode())
            item = {"url": d["u"], "title": d.get("t", ""), "raw_title": d.get("r") or d.get("t", ""),
                    "performer": d.get("p", ""), "source": d.get("s", ""), "dur_sec": d.get("d", 0), "referer": ""}
        except Exception:
            return self._plain(400, b"bad request", head)

        res = fetch_audio(item)
        if not res or not os.path.exists(res["path"]):
            return self._plain(404, b"not found", head)

        fp = res["path"]
        size = os.path.getsize(fp)
        start, end, code = 0, size - 1, 200
        rng = self.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                end = min(end, size - 1)
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True
                    return
                code = 206

        self.send_response(code)
        self.send_header("Content-Type", "audio/mp4" if fp.endswith(".m4a") else "audio/mpeg")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        if head:
            return
        with open(fp, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(65536, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)


def start_web_server():
    server = ThreadingHTTPServer(("0.0.0.0", PORT), WebHandler)
    server.daemon_threads = True
    log(f"🌐 Web server {PORT}-portda ishga tushdi. PUBLIC_URL={PUBLIC_URL or 'yo`q'}")
    server.serve_forever()


# ==========================================
# 18. ISHGA TUSHIRISH
# ==========================================
if __name__ == "__main__":
    threading.Thread(target=start_web_server, daemon=True).start()
    init_and_load_supabase()
    threading.Thread(target=background_supabase_sync_worker, daemon=True).start()
    threading.Thread(target=cleanup_worker, daemon=True).start()

    try:
        bot.remove_webhook()
        time.sleep(1)
    except Exception:
        pass

    log(f"🚀 Tarona Bot v3.3 (curl_cffi={HAS_CFFI}) ishga tushdi.")
    while True:
        try:
            setup_bot_commands()
            bot.infinity_polling(timeout=20, long_polling_timeout=20, skip_pending=True,
                                 allowed_updates=telebot.util.update_types)
        except Exception as err:
            if "409" in str(err):
                log("⚠️ 409 Conflict — eski nusxa o'chishini 10s kutamiz...")
                time.sleep(10)
            else:
                log(f"Qayta ulanilmoqda ({err})...")
                time.sleep(3)
