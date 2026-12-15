#!/usr/bin/env python3
"""
Arkael Downloader Bot — bot Telegram untuk mengunduh video.

Kirim link video dari YouTube, TikTok, Instagram, Facebook, atau X,
bot akan mengunduhnya lalu mengirim videonya kembali ke chat.

Gratis 5 unduhan/hari (reset 00:00 WIB). Token berbayar memberi akses
unlimited (berdasarkan hari): beli lewat menu Beli Unlimited (QRIS),
tukar kode dengan /redeem, atau diaktifkan langsung oleh Dev.

Jalankan:
    TELEGRAM_BOT_TOKEN=xxx python3 bot.py
atau isi file .env (lihat .env.example) lalu:
    python3 bot.py
"""
import asyncio
import contextlib
import contextvars
import json
import logging
import os
import re
import secrets
import shutil
import string
import subprocess
import tempfile
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

import yt_dlp
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

BASE_DIR = Path(__file__).resolve().parent


def _load_dotenv(path: Path = BASE_DIR / ".env") -> None:
    """Muat .env sederhana (KEY=VALUE), tanpa menimpa environment yang ada."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        os.environ.setdefault(key.strip(), val.strip().strip("\"'"))


_load_dotenv()

# ---------------------------------------------------------------- config
TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
ADMIN_ID = int(os.environ.get("ADMIN_ID", "0") or 0)
MAX_FILE_MB = int(os.environ.get("MAX_FILE_MB", "48"))
MAX_BYTES = MAX_FILE_MB * 1024 * 1024
TELEGRAM_SEND_LIMIT = 50 * 1024 * 1024  # batas kirim file Bot API: 50 MB
MAX_CONCURRENT = int(os.environ.get("MAX_CONCURRENT", "3"))
FREE_DAILY_LIMIT = int(os.environ.get("FREE_DAILY_LIMIT", "5"))
DOWNLOAD_DIR = Path(os.environ.get("DOWNLOAD_DIR", tempfile.gettempdir())) / "arkael-dl"

WIB = timezone(timedelta(hours=7))
DATA_FILE = BASE_DIR / "data" / "usage.json"

# Pesan bot terhapus otomatis setelah ini (menit) agar chat tidak penuh.
# 0 = mati. Diatur lewat env AUTO_DELETE_MINUTES.
AUTO_DELETE_MINUTES = int(os.environ.get("AUTO_DELETE_MINUTES", "5"))
AUTO_DELETE_SECONDS = max(0, AUTO_DELETE_MINUTES * 60)

# ---------------------------------------------------------------- hapus otomatis pesan bot
_DELETE_TASKS: dict[tuple[int, int], tuple[object, asyncio.Task]] = {}
_NO_AUTODELETE = contextvars.ContextVar("no_autodelete", default=False)


async def _delete_message_later(bot, chat_id, message_id, delay, token):
    try:
        await asyncio.sleep(delay)
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except asyncio.CancelledError:
        raise
    except Exception:
        pass
    finally:
        cur = _DELETE_TASKS.get((chat_id, message_id))
        if cur is not None and cur[0] is token:
            _DELETE_TASKS.pop((chat_id, message_id), None)


def _schedule_delete(bot, chat_id, message_id, delay=AUTO_DELETE_SECONDS):
    """Jadwalkan hapus pesan bot (timer diperbarui tiap pesan diedit)."""
    if delay <= 0 or not chat_id or not message_id:
        return
    old = _DELETE_TASKS.pop((chat_id, message_id), None)
    if old is not None:
        old[1].cancel()
    token = object()
    task = asyncio.create_task(
        _delete_message_later(bot, chat_id, message_id, delay, token)
    )
    _DELETE_TASKS[(chat_id, message_id)] = (token, task)


@contextlib.contextmanager
def _keep_message():
    """Kirim pesan tanpa hapus otomatis (untuk pesan pembayaran/pemberian)."""
    token = _NO_AUTODELETE.set(True)
    try:
        yield
    finally:
        _NO_AUTODELETE.reset(token)


def _wrap_send(orig):
    async def wrapped(self, *args, **kwargs):
        msg = await orig(self, *args, **kwargs)
        if not _NO_AUTODELETE.get():
            chat_id = getattr(msg, "chat_id", None)
            message_id = getattr(msg, "message_id", None)
            if chat_id and message_id:
                _schedule_delete(self, chat_id, message_id)
        return msg
    wrapped._arkael_autodelete = True
    return wrapped


def _wrap_edit(orig):
    async def wrapped(self, *args, **kwargs):
        result = await orig(self, *args, **kwargs)
        if not _NO_AUTODELETE.get():
            if hasattr(result, "message_id"):
                _schedule_delete(self, result.chat_id, result.message_id)
            elif result is True:
                chat_id = kwargs.get("chat_id")
                message_id = kwargs.get("message_id")
                if chat_id and message_id:
                    _schedule_delete(self, chat_id, message_id)
        return result
    wrapped._arkael_autodelete = True
    return wrapped


def _install_autodelete(app) -> None:
    """Bungkus method kirim/edit di level class Bot agar pesannya terhapus otomatis.

    PTB melarang setattr di instance Bot (TelegramObject.__setattr__),
    jadi patch dilakukan di class telegram.Bot. Semua pesan bot (balasan,
    file, menu yang diedit) ikut jadwal hapus; tiap edit memperbarui
    timer 5 menit dari edit terakhir.
    Pesan pembayaran/pemberian dikecualikan lewat _keep_message().
    """
    if AUTO_DELETE_SECONDS <= 0:
        return
    for name in ("send_message", "send_photo", "send_document", "send_video", "send_audio"):
        orig = getattr(Bot, name, None)
        if orig is not None and not getattr(orig, "_arkael_autodelete", False):
            setattr(Bot, name, _wrap_send(orig))
    for name in ("edit_message_text", "edit_message_caption"):
        orig = getattr(Bot, name, None)
        if orig is not None and not getattr(orig, "_arkael_autodelete", False):
            setattr(Bot, name, _wrap_edit(orig))


async def _error_handler(update, context) -> None:
    """Abaikan error karena pesan sudah terhapus otomatis (bukan bug)."""
    err = context.error
    if isinstance(err, BadRequest):
        text = str(err).lower()
        if ("not found" in text or "message to edit" in text
                or "message to delete" in text or "can't be deleted" in text):
            log.info("pesan sudah terhapus otomatis, abaikan: %s", err)
            return
    log.exception("Error di handler: %s", err)

def _qris_path(env_name: str, default: str) -> Path:
    raw = os.environ.get(env_name, default).strip()
    p = Path(raw)
    if not p.is_absolute():
        p = BASE_DIR / p
    return p


QRIS_IMAGES = {
    "shopeepay": _qris_path("QRIS_SHOPEEPAY", "qris-shopeepay.jpg"),
    "gopay": _qris_path("QRIS_GOPAY", "qris-gopay.jpg"),
}
QRIS_LABELS = {"shopeepay": "ShopeePay", "gopay": "GoPay"}

SUPPORTED_HOSTS = (
    "youtube.com", "youtu.be", "tiktok.com",
    "instagram.com", "facebook.com", "fb.watch",
    "x.com", "twitter.com",
)

URL_RE = re.compile(r"https?://[^\s]+")


def _parse_packages(raw: str) -> list[tuple[int, int]]:
    """'7:10000,30:25000' -> [(7, 10000), (30, 25000)]."""
    out = []
    for part in raw.split(","):
        part = part.strip()
        if not part or ":" not in part:
            continue
        d, a = part.split(":", 1)
        try:
            out.append((int(d), int(a)))
        except ValueError:
            continue
    return out or [(1, 10000), (3, 20000), (7, 35000), (14, 45000), (30, 50000)]


PACKAGES = _parse_packages(
    os.environ.get("PACKAGES", "1:10000,3:20000,7:35000,14:45000,30:50000")
)

# Arkael AI untuk balasan otomatis (OpenAI-compatible, gratis tanpa kunci)
ARKAEL_AI_URL = os.environ.get(
    "ARKAEL_AI_URL", "https://arkaelcliper.us.ci/v1/chat/completions"
).strip()
ARKAEL_AI_MODEL = os.environ.get("ARKAEL_AI_MODEL", "arkael-ai").strip()
ARKAEL_API_KEY = os.environ.get("ARKAEL_API_KEY", "").strip()
AI_MAX_TOKENS = int(os.environ.get("AI_MAX_TOKENS", "300"))
AI_TIMEOUT = int(os.environ.get("AI_TIMEOUT", "30"))

# Monitor VPS (Dev-only) — bot ini jalan di VPS Adi, jadi yang dipantau host lokal.
MONITOR_SERVICES = [
    s.strip()
    for s in os.environ.get("MONITOR_SERVICES", "keyboxer,downloader").split(",")
    if s.strip()
]
MONITOR_INTERVAL = int(os.environ.get("MONITOR_INTERVAL", "300"))
DISK_ALERT_PCT = int(os.environ.get("DISK_ALERT_PCT", "90"))
RAM_ALERT_PCT = int(os.environ.get("RAM_ALERT_PCT", "90"))
# Website yang ikut dipantau (cek HTTP 200 tiap MONITOR_INTERVAL).
MONITOR_WEBSITES = [
    u.strip()
    for u in os.environ.get(
        "MONITOR_WEBSITES",
        "https://arkaelcliper.us.ci/,https://arkaelai.us.ci/",
    ).split(",")
    if u.strip()
]
WEBSITE_TIMEOUT = int(os.environ.get("WEBSITE_TIMEOUT", "15"))

HELP_TEXT = (
    "Kirim link video, saya unduhkan.\n\n"
    "Didukung:\n"
    "- YouTube (termasuk Shorts)\n"
    "- TikTok\n"
    "- Instagram (Reels & postingan)\n"
    "- Facebook (termasuk Reels)\n"
    "- X / Twitter\n\n"
    f"Batas ukuran video: {MAX_FILE_MB} MB (batas kirim bot Telegram 50 MB).\n"
    "Kalau video terlalu besar, coba link lain yang lebih pendek.\n\n"
    f"Gratis {FREE_DAILY_LIMIT} unduhan per hari (reset 00:00 WIB).\n"
    "Mau unlimited? Tekan Beli Unlimited di /start.\n\n"
    "Tiap link bisa dipilih kualitasnya: 360p, 720p, 1080p, Otomatis, atau MP3 (audio saja)."
)

PLATFORM_TEXT = (
    "Platform yang didukung:\n\n"
    "- YouTube (termasuk Shorts)\n"
    "- TikTok\n"
    "- Instagram (Reels & postingan)\n"
    "- Facebook (termasuk Reels)\n"
    "- X / Twitter\n\n"
    f"Maksimal {MAX_FILE_MB} MB per video, kualitas sampai 1080p."
)

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("downloader-bot")
# httpx INFO mencatat URL api.telegram.org/bot<TOKEN>/... utuh ke journal,
# jadi token bot bocor ke log. Cukup WARNING untuk httpx/httpcore.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


# ---------------------------------------------------------------- data (kuota, unlimited, token, pembayaran)
def _today() -> str:
    return datetime.now(WIB).strftime("%Y-%m-%d")


def _fresh_data() -> dict:
    return {
        "date": _today(),
        "users": {},
        "total_today": 0,
        "total_all": 0,
        "unlimited": {},
        "tokens": {},
        "picks": {},
        "payments": {},
        "profiles": {},
        "groups": {},
    }


def _load_data() -> dict:
    try:
        data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return _fresh_data()
    except Exception:
        return _fresh_data()
    base = _fresh_data()
    base.update(data)
    if base.get("date") != _today():
        base["date"] = _today()
        base["users"] = {}
        base["total_today"] = 0
    return base


def _save_data() -> None:
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    DATA_FILE.write_text(json.dumps(_DATA), encoding="utf-8")


def _refresh_data() -> None:
    global _DATA
    if _DATA.get("date") != _today():
        _DATA = _load_data()


_DATA = _load_data()


def _is_dev(user_id: int) -> bool:
    return ADMIN_ID != 0 and user_id == ADMIN_ID


def _unlimited_until(user_id: int) -> datetime | None:
    exp = _DATA["unlimited"].get(str(user_id))
    if not exp:
        return None
    try:
        dt = datetime.fromisoformat(exp)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=WIB)
    return dt if dt > datetime.now(WIB) else None


def _has_unlimited(user_id: int) -> bool:
    return _is_dev(user_id) or _unlimited_until(user_id) is not None


def _quota_left(user_id: int) -> int:
    _refresh_data()
    if _has_unlimited(user_id):
        return FREE_DAILY_LIMIT
    used = _DATA["users"].get(str(user_id), 0)
    return max(0, FREE_DAILY_LIMIT - used)


def _record_download(user_id: int) -> None:
    _refresh_data()
    key = str(user_id)
    _DATA["users"][key] = _DATA["users"].get(key, 0) + 1
    _DATA["total_today"] += 1
    _DATA["total_all"] += 1
    _save_data()


def _grant_unlimited(user_id: int, days: int) -> datetime:
    _refresh_data()
    now = datetime.now(WIB)
    cur = _unlimited_until(user_id)
    start = cur if cur and cur > now else now
    expiry = start + timedelta(days=days)
    _DATA["unlimited"][str(user_id)] = expiry.isoformat()
    _save_data()
    return expiry


def _track_user(user, chat=None) -> None:
    """Catat identitas pengguna (dan grup) untuk daftar /users khusus Dev."""
    if user is None:
        return
    _refresh_data()
    key = str(user.id)
    prof = _DATA["profiles"].get(key) or {}
    prof["name"] = (getattr(user, "first_name", "") or "")[:64]
    prof["username"] = (getattr(user, "username", "") or "")[:64]
    prof["last"] = _today()
    if chat is not None:
        if chat.type == "private":
            prof["private"] = True
        else:
            groups = prof.get("groups") or []
            if chat.id not in groups:
                groups.append(chat.id)
            prof["groups"] = groups
            title = (getattr(chat, "title", "") or "")[:64]
            if title:
                _DATA["groups"][str(chat.id)] = {"title": title, "last": _today()}
    _DATA["profiles"][key] = prof
    _save_data()


def _display_name(user_id: int) -> str:
    prof = _DATA.get("profiles", {}).get(str(user_id), {})
    name = prof.get("name") or ""
    uname = prof.get("username")
    if uname:
        return f"{name} (@{uname})" if name else f"@{uname}"
    return name or str(user_id)


def _resolve_user(who: str) -> tuple[int | None, str]:
    """Cari user dari ID angka atau username. Kembalikan (id, label)."""
    who = (who or "").strip()
    if not who:
        return None, ""
    if who.lstrip("-").isdigit():
        uid = int(who)
        return uid, _display_name(uid)
    uname = who.lstrip("@").lower()
    for uid, prof in _DATA.get("profiles", {}).items():
        if (prof.get("username") or "").lower() == uname:
            return int(uid), _display_name(int(uid))
    return None, ""


def _rupiah(amount: int) -> str:
    return "Rp" + f"{amount:,}".replace(",", ".")


_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _new_token_code() -> str:
    return "DL-" + "".join(secrets.choice(_CODE_ALPHABET) for _ in range(6))


# ---------------------------------------------------------------- balasan AI (Arkael AI)
def _ai_system_prompt() -> str:
    packages = ", ".join(f"{d} hari {_rupiah(a)}" for d, a in PACKAGES)
    return (
        "Kamu adalah asisten bot Telegram Arkael Downloader Bot. "
        "Tugasmu membantu user mengunduh video dan menjawab pertanyaan seputar bot ini, "
        "dalam bahasa Indonesia yang singkat, ramah, dan natural.\n\n"
        "Fakta tentang bot ini:\n"
        "- User mengirim link video (YouTube, TikTok, Instagram, Facebook, X), lalu memilih kualitas 360p/720p/1080p/Otomatis/MP3, bot mengunduh dan mengirim hasilnya.\n"
        f"- Gratis {FREE_DAILY_LIMIT} unduhan per hari (reset 00:00 WIB).\n"
        f"- Paket Unlimited (download tanpa batas kuota harian): {packages}.\n"
        "- Cara beli: tekan Beli Unlimited di /start, pilih paket, bayar lewat QRIS ShopeePay atau GoPay, lalu kirim foto bukti transfer di chat. Admin mengecek dan mengaktifkan unlimited.\n"
        "- Token unlimited juga bisa ditukar dengan perintah /redeem KODE.\n"
        "- Batas kirim video bot Telegram 50 MB; video 1080p yang panjang biasanya melebihi batas, sarankan 720p/360p.\n\n"
        "Aturan:\n"
        "- Jangan pernah mengklaim pembayaran sudah disetujui atau unlimited sudah aktif — aktivasi hanya dilakukan admin setelah bukti dicek.\n"
        "- Jangan mengubah harga atau membuat janji di luar fakta di atas.\n"
        "- Kalau user bertanya di luar topik bot, jawab singkat saja."
    )


def _ai_chat(messages: list[dict]) -> str | None:
    """Tanya Arkael AI (OpenAI-compatible). Kembalikan teks balasan atau None bila gagal."""
    body = json.dumps({
        "model": ARKAEL_AI_MODEL,
        "messages": messages,
        "max_tokens": AI_MAX_TOKENS,
        "temperature": 0.7,
    }).encode("utf-8")
    # Cloudflare/server menolak User-Agent default Python-urllib (403),
    # jadi pakai UA browser agar permintaan tidak ditolak.
    req = urllib.request.Request(
        ARKAEL_AI_URL,
        data=body,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
        },
        method="POST",
    )
    if ARKAEL_API_KEY:
        req.add_header("Authorization", f"Bearer {ARKAEL_API_KEY}")
    try:
        with urllib.request.urlopen(req, timeout=AI_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        choices = data.get("choices") or []
        if not choices:
            return None
        content = (choices[0].get("message") or {}).get("content")
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            )
        return content.strip() if isinstance(content, str) and content.strip() else None
    except Exception:
        log.exception("Arkael AI gagal")
        return None


def _mentioned(msg, bot) -> tuple[bool, str]:
    """Kembalikan (pesan ditujukan ke bot?, teks tanpa mention bot).
    Ditujukan ke bot bila pesannya me-mention bot, atau membalas pesan bot."""
    username = (getattr(bot, "username", "") or "").lower()
    bot_id = getattr(bot, "id", None)
    text = msg.text or ""
    found = False
    for e in msg.entities or []:
        if e.type == "mention":
            mention = text[e.offset:e.offset + e.length].lower()
            if username and mention == f"@{username}":
                found = True
        elif e.type == "text_mention" and bot_id and getattr(e, "user", None) and e.user.id == bot_id:
            found = True
    if not found:
        replied = getattr(msg, "reply_to_message", None)
        if (
            replied is not None
            and bot_id
            and getattr(replied, "from_user", None) is not None
            and replied.from_user.id == bot_id
        ):
            found = True
    if not found:
        return False, text
    if username:
        text = re.sub(r"@" + re.escape(username), "", text, flags=re.IGNORECASE)
    return True, text.strip()


async def _ai_answer(msg, question: str) -> None:
    await msg.chat.send_action(ChatAction.TYPING)
    messages = [
        {"role": "system", "content": _ai_system_prompt()},
        {"role": "user", "content": question},
    ]
    reply = await asyncio.to_thread(_ai_chat, messages)
    if reply:
        await msg.reply_text(reply)
    else:
        await msg.reply_text(
            "Maaf, saya sedang tidak bisa menjawab. Coba lagi nanti, "
            "atau kirim link video untuk diunduh."
        )


def _cleanup_stale_downloads() -> None:
    """Hapus sisa folder unduhan dari proses sebelumnya (auto-delete).

    File unduhan tiap download juga langsung dihapus setelah video
    terkirim (lihat _process), jadi VPS tidak menumpuk file video.
    """
    try:
        DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
        for child in DOWNLOAD_DIR.iterdir():
            if child.is_dir() and child.name.startswith("dl-"):
                shutil.rmtree(child, ignore_errors=True)
                log.info("hapus sisa unduhan: %s", child)
    except Exception:
        log.exception("gagal bersihkan sisa unduhan")


# ---------------------------------------------------------------- monitor VPS (Dev-only)
def _fmt_size(kb: int) -> str:
    if kb >= 1024 * 1024:
        return f"{kb / (1024 * 1024):.1f} GB"
    if kb >= 1024:
        return f"{kb / 1024:.0f} MB"
    return f"{kb} KB"


def _vps_stats() -> dict:
    """Statistik host lokal (RAM, load, disk, uptime)."""
    mem = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            parts = line.split(":")
            if len(parts) == 2:
                mem[parts[0].strip()] = parts[1].strip()
    except Exception:
        pass
    try:
        total_kb = int(mem.get("MemTotal", "0").split()[0])
        avail_kb = int(mem.get("MemAvailable", "0").split()[0])
    except Exception:
        total_kb = avail_kb = 0
    used_kb = max(0, total_kb - avail_kb)
    ram_pct = round(used_kb * 100 / total_kb) if total_kb else 0
    try:
        load1, load5, load15 = os.getloadavg()
    except Exception:
        load1 = load5 = load15 = 0.0
    try:
        usage = shutil.disk_usage("/")
        disk_pct = round(usage.used * 100 / usage.total) if usage.total else 0
        disk_total, disk_used, disk_free = usage.total, usage.used, usage.free
    except Exception:
        disk_pct = 0
        disk_total = disk_used = disk_free = 0
    try:
        uptime_s = float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
    except Exception:
        uptime_s = 0.0
    return {
        "ram_total_kb": total_kb,
        "ram_used_kb": used_kb,
        "ram_pct": ram_pct,
        "load1": load1,
        "load5": load5,
        "load15": load15,
        "disk_total": disk_total,
        "disk_used": disk_used,
        "disk_free": disk_free,
        "disk_pct": disk_pct,
        "uptime_days": int(uptime_s // 86400),
        "uptime_hours": int((uptime_s % 86400) // 3600),
    }


def _vps_text() -> str:
    s = _vps_stats()
    return (
        "Status VPS (tempat bot jalan)\n\n"
        f"RAM: {_fmt_size(s['ram_used_kb'])} / {_fmt_size(s['ram_total_kb'])} ({s['ram_pct']}%)\n"
        f"CPU load: {s['load1']:.2f} / {s['load5']:.2f} / {s['load15']:.2f}\n"
        f"Disk: {_fmt_size(s['disk_used'] // 1024)} / {_fmt_size(s['disk_total'] // 1024)} "
        f"({s['disk_pct']}%) — sisa {_fmt_size(s['disk_free'] // 1024)}\n"
        f"Uptime: {s['uptime_days']} hari {s['uptime_hours']} jam"
    )


def _service_states(services=None) -> dict:
    """Status tiap service systemd (is-active)."""
    states = {}
    for svc in (services if services is not None else MONITOR_SERVICES):
        try:
            r = subprocess.run(
                ["systemctl", "is-active", svc],
                capture_output=True, text=True, timeout=10,
            )
            states[svc] = r.stdout.strip() or "unknown"
        except Exception:
            states[svc] = "unknown"
    return states


def _services_text(states=None) -> str:
    states = states if states is not None else _service_states()
    lines = ["Service di VPS:"]
    for svc, state in states.items():
        emoji = "🟢" if state == "active" else "🔴"
        lines.append(f"{emoji} {svc}: {state}")
    return "\n".join(lines)


# Cloudflare/server menolak User-Agent default Python-urllib (403),
# jadi pakai UA browser agar permintaan tidak ditolak.
_MOZILLA_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
_MOBILE_UA = ("Mozilla/5.0 (Linux; Android 14; SM-S918B) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126.0.0.0 Mobile Safari/537.36")


def _website_name(url: str) -> str:
    """Nama pendek untuk URL yang dipantau."""
    host = urlparse(url).netloc.lower()
    if "arkaelai" in host:
        return "Arkael AI"
    if "arkaelcliper" in host:
        return "Arkael Clipper"
    return host or url


def _website_states(urls=None) -> dict:
    """Cek tiap website: 'up' bila HTTP 200, 'down' bila gagal."""
    states = {}
    for url in (urls if urls is not None else MONITOR_WEBSITES):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": _MOZILLA_UA}, method="GET"
            )
            with urllib.request.urlopen(req, timeout=WEBSITE_TIMEOUT) as resp:
                resp.read(1)
                states[url] = "up" if resp.status == 200 else f"down ({resp.status})"
        except urllib.error.HTTPError as e:
            states[url] = f"down ({e.code})"
        except Exception:
            states[url] = "down"
    return states


def _websites_text(states=None) -> str:
    states = states if states is not None else _website_states()
    lines = ["Website:"]
    for url, state in states.items():
        emoji = "🟢" if state == "up" else "🔴"
        lines.append(f"{emoji} {_website_name(url)}: {state}")
    return "\n".join(lines)


_MONITOR_STATE: dict = {"services": {}, "websites": {}, "disk_alert": False, "ram_alert": False}


def _monitor_check() -> list[str]:
    """Satu kali cek; kembalikan daftar alert (kosong bila tidak ada perubahan)."""
    alerts = []
    states = _service_states()
    prev = _MONITOR_STATE.get("services", {})
    for svc, state in states.items():
        was = prev.get(svc)
        if was is None:
            continue  # pertama kali: catat saja, jangan alert
        if was == "active" and state != "active":
            alerts.append(f"Service {svc} MATI ({state}). Cek VPS.")
        elif was != "active" and state == "active":
            alerts.append(f"Service {svc} sudah aktif lagi.")
    _MONITOR_STATE["services"] = states
    web = _website_states()
    prev_web = _MONITOR_STATE.get("websites", {})
    for url, state in web.items():
        name = _website_name(url)
        was = prev_web.get(url)
        if was is None:
            continue  # pertama kali: catat saja, jangan alert
        if was == "up" and state != "up":
            alerts.append(f"Website {name} DOWN ({state}). Cek VPS/tunnel.")
        elif was != "up" and state == "up":
            alerts.append(f"Website {name} sudah hidup lagi.")
    _MONITOR_STATE["websites"] = web
    stats = _vps_stats()
    if stats["disk_pct"] >= DISK_ALERT_PCT and not _MONITOR_STATE.get("disk_alert"):
        alerts.append(
            f"Disk VPS hampir penuh: {stats['disk_pct']}% "
            f"(sisa {_fmt_size(stats['disk_free'] // 1024)})."
        )
        _MONITOR_STATE["disk_alert"] = True
    elif stats["disk_pct"] < DISK_ALERT_PCT and _MONITOR_STATE.get("disk_alert"):
        alerts.append(f"Disk VPS lega lagi: {stats['disk_pct']}%.")
        _MONITOR_STATE["disk_alert"] = False
    if stats["ram_pct"] >= RAM_ALERT_PCT and not _MONITOR_STATE.get("ram_alert"):
        alerts.append(f"RAM VPS hampir penuh: {stats['ram_pct']}%.")
        _MONITOR_STATE["ram_alert"] = True
    elif stats["ram_pct"] < RAM_ALERT_PCT and _MONITOR_STATE.get("ram_alert"):
        alerts.append(f"RAM VPS lega lagi: {stats['ram_pct']}%.")
        _MONITOR_STATE["ram_alert"] = False
    return alerts


async def _monitor_loop(app) -> None:
    """Cek berkala tiap MONITOR_INTERVAL detik; alert ke Dev saat ada perubahan."""
    await asyncio.sleep(60)  # beri waktu bot start dulu
    while True:
        try:
            for text in await asyncio.to_thread(_monitor_check):
                # Alert tidak ikut hapus otomatis — Dev harus sempat baca.
                with _keep_message():
                    await app.bot.send_message(chat_id=ADMIN_ID, text=text)
        except Exception:
            log.exception("monitor VPS gagal")
        await asyncio.sleep(MONITOR_INTERVAL)


async def _post_init(app: Application) -> None:
    asyncio.create_task(_monitor_loop(app))


# ---------------------------------------------------------------- helpers
def find_url(text: str) -> str | None:
    """Ambil URL pertama dari teks."""
    m = URL_RE.search(text or "")
    return m.group(0).rstrip(").,") if m else None


def is_supported(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return any(h in host for h in SUPPORTED_HOSTS)


_FB_HOSTS = ("facebook.com", "fb.watch", "fb.com")


def _is_facebook(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return any(h in host for h in _FB_HOSTS)


def _fb_canonical(url: str) -> str:
    """URL Facebook hasil redirect -> bentuk kanonis yang dikenali extractor
    yt-dlp: /reel/<id>, /watch/?v=<id>, /<page>/videos/<id>. Tracking dibuang."""
    u = urlparse(url)
    if "/login" in (u.path or ""):
        nxt = (parse_qs(u.query).get("next") or [""])[0]
        if nxt:
            return _fb_canonical(unquote(nxt))
    path = u.path or ""
    m = re.search(r"/reel/(\d+)", path)
    if m:
        return f"https://www.facebook.com/reel/{m.group(1)}"
    m = re.search(r"/videos/(\d+)", path)
    if m:
        return f"https://www.facebook.com/watch/?v={m.group(1)}"
    v = (parse_qs(u.query).get("v") or [""])[0]
    if v.isdigit():
        return f"https://www.facebook.com/watch/?v={v}"
    return url


def _resolve_facebook_url(url: str) -> str:
    """facebook.com/share/r/... dan fb.watch/... adalah link pendek: extractor
    Facebook yt-dlp tidak mengenalinya, jatuh ke generic dan kena login wall
    ("butuh cookies") walau videonya publik. Ikuti redirect-nya dengan UA
    browser sampai URL reel/video asli, lalu kanonisasi. Gagal resolve =
    kembalikan URL asal (perilaku lama)."""
    u = urlparse(url)
    if not _is_facebook(url):
        return url
    if not ("/share/" in u.path or "fb.watch" in u.netloc.lower()):
        return _fb_canonical(url)
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": _MOZILLA_UA,
                     "Accept-Language": "id-ID,id;q=0.9,en;q=0.8"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            final = resp.geturl()
        return _fb_canonical(final)
    except Exception:
        log.warning("resolve link Facebook gagal: %s", url)
        return url


def _ydl_opts(out_dir: Path, quality: str = "auto", url: str = "", ua: str = "") -> dict:
    if quality == "mp3":
        opts = {
            "format": "bestaudio/best",
            "outtmpl": str(out_dir / "%(title).60s-%(id)s.%(ext)s"),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "max_filesize": MAX_BYTES,
            "socket_timeout": 30,
            "retries": 3,
            "fragment_retries": 3,
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192",
                },
            ],
        }
    else:
        height = {"360": 360, "720": 720, "1080": 1080, "auto": 720}.get(quality, 720)
        opts = {
            "format": f"bestvideo[height<={height}]+bestaudio/best[height<={height}]/best",
            "outtmpl": str(out_dir / "%(title).60s-%(id)s.%(ext)s"),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "merge_output_format": "mp4",
            "max_filesize": MAX_BYTES,
            "socket_timeout": 30,
            "retries": 3,
            "fragment_retries": 3,
            "concurrent_fragment_downloads": 4,
            "postprocessors": [
                {"key": "FFmpegVideoConvertor", "preferedformat": "mp4"},
            ],
        }
    if _is_facebook(url):
        opts["http_headers"] = {
            "User-Agent": ua or _MOZILLA_UA,
            "Accept-Language": "id-ID,id;q=0.9,en;q=0.8",
        }
        # Impersonate TLS Chrome bila curl_cffi terpasang di VPS (opsional,
        # tanpa itu yt-dlp tetap jalan jalur biasa). Facebook sering
        # membedakan fingerprint TLS client non-browser.
        try:
            import curl_cffi  # noqa: F401
            # yt-dlp menuntut objek ImpersonateTarget, bukan string:
            # string "chrome" memicu AssertionError di
            # _impersonate_target_available (journal 15 Des 2026).
            from yt_dlp.networking.impersonate import ImpersonateTarget
            opts["impersonate"] = ImpersonateTarget.from_str("chrome")
        except Exception:
            pass
    cookies = BASE_DIR / "cookies.txt"
    if cookies.exists():
        opts["cookiefile"] = str(cookies)
    return opts


def _fb_video_id(url: str) -> str:
    u = urlparse(url)
    m = re.search(r"/(?:reel|videos)/(\d+)", u.path or "")
    if m:
        return m.group(1)
    v = (parse_qs(u.query).get("v") or [""])[0]
    return v if v.isdigit() else ""


def _fb_candidates(url: str) -> list[tuple[str, str, str]]:
    """Jalur alternatif Facebook sebelum menyerah (tanpa cookies user):
    (label, url, user-agent). www desktop -> m.facebook UA mobile ->
    embed plugins/video.php -> mbasic. Graph API butuh token, tidak dipakai."""
    canon = _fb_canonical(url)
    vid = _fb_video_id(canon)
    out = [("www", canon, _MOZILLA_UA)]
    if vid:
        out.append(("m", f"https://m.facebook.com/reel/{vid}", _MOBILE_UA))
        out.append(("embed",
                    "https://www.facebook.com/plugins/video.php?href="
                    + quote(canon, safe="") + "&show_text=false",
                    _MOZILLA_UA))
        out.append(("mbasic", f"https://mbasic.facebook.com/reel/{vid}",
                    _MOBILE_UA))
    seen, uniq = set(), []
    for item in out:
        if item[1] not in seen:
            seen.add(item[1]); uniq.append(item)
    return uniq


_FB_MEDIA_KEYS = ("browser_native_hd_url", "playable_url_quality_hd",
                  "hd_src", "browser_native_sd_url", "playable_url",
                  "sd_src")


def _fb_media_urls(html: str) -> list[str]:
    """Ambil URL media langsung dari HTML halaman Facebook (JSON tertanam).
    Urutan HD dulu. URL di-unescape dari bentuk \u0025/\\/ khas FB."""
    found = []
    for key in _FB_MEDIA_KEYS:
        for m in re.finditer(r'"' + key + r'"\s*:\s*"([^"]+)"', html or ""):
            u = m.group(1).replace("\\/", "/")
            try:
                u = u.encode().decode("unicode_escape")
            except Exception:
                pass
            u = unquote(u)
            if u.startswith("http") and u not in found:
                found.append(u)
    return found


def _fb_scrape_download(url: str, tmp: Path) -> tuple[Path, dict]:
    """Fallback terakhir: baca halaman mbasic/m/www, ambil URL media
    langsung dari HTML, unduh file-nya. Tanpa cookies."""
    vid = _fb_video_id(url)
    pages = []
    if vid:
        pages = [f"https://mbasic.facebook.com/reel/{vid}",
                 f"https://m.facebook.com/reel/{vid}",
                 f"https://www.facebook.com/reel/{vid}"]
    last = None
    for page in pages:
        try:
            req = urllib.request.Request(page, headers={
                "User-Agent": _MOBILE_UA,
                "Accept-Language": "id-ID,id;q=0.9,en;q=0.8"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                html = resp.read().decode("utf-8", "ignore")
            media = _fb_media_urls(html)
            log.warning("fb scrape %s: %d url media", page, len(media))
            for media_url in media:
                req = urllib.request.Request(media_url, headers={
                    "User-Agent": _MOBILE_UA,
                    "Referer": "https://www.facebook.com/"})
                dest = tmp / f"facebook-{vid}.mp4"
                with urllib.request.urlopen(req, timeout=120) as resp, \
                        dest.open("wb") as f:
                    shutil.copyfileobj(resp, f)
                if dest.stat().st_size > 0:
                    if dest.stat().st_size > MAX_BYTES:
                        raise RuntimeError("max-filesize terlampaui")
                    return dest, {"title": "Video Facebook", "id": vid}
        except Exception as e:
            last = e
            log.warning("fb scrape gagal %s: %s", page, e)
    raise last or RuntimeError("tidak ada url media facebook")


def _download_facebook(url: str, tmp: Path, quality: str) -> tuple[Path, dict]:
    """Coba semua jalur Facebook berurutan; log error asli tiap jalur ke
    journal (tidak ditampilkan ke user), baru menyerah dengan error terakhir."""
    last = None
    for label, cand, ua in _fb_candidates(url):
        try:
            with yt_dlp.YoutubeDL(_ydl_opts(tmp, quality, cand, ua)) as ydl:
                info = ydl.extract_info(cand, download=True)
            files = [p for p in tmp.iterdir() if p.is_file()]
            if not files:
                raise RuntimeError("tidak ada file hasil unduhan")
            log.warning("fb jalur %s berhasil: %s", label, cand)
            return max(files, key=lambda p: p.stat().st_size), info
        except Exception as e:
            last = e
            log.warning("fb jalur %s gagal %s: %s", label, cand, e)
            for p in tmp.iterdir():
                if p.is_file():
                    p.unlink(missing_ok=True)
    try:
        return _fb_scrape_download(url, tmp)
    except Exception as e:
        log.warning("fb scrape semua gagal %s: %s", url, e)
        raise last or e



def download_video(url: str, quality: str = "auto") -> tuple[Path, dict]:
    """Unduh satu video. Jalankan di thread terpisah.

    Kembalikan (path file, info yt-dlp). Folder temp dibuat di dalam
    DOWNLOAD_DIR dan wajib dihapus pemanggil setelah file dikirim.
    """
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="dl-", dir=DOWNLOAD_DIR))
    try:
        url = _resolve_facebook_url(url)
        if _is_facebook(url):
            return _download_facebook(url, tmp, quality)
        with yt_dlp.YoutubeDL(_ydl_opts(tmp, quality, url)) as ydl:
            info = ydl.extract_info(url, download=True)
        files = [p for p in tmp.iterdir() if p.is_file()]
        if not files:
            raise RuntimeError("tidak ada file hasil unduhan")
        path = max(files, key=lambda p: p.stat().st_size)
        return path, info
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


# ---------------------------------------------------------------- menu
def _menu_keyboard(user_id: int) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton("Cara Pakai", callback_data="menu:help"),
         InlineKeyboardButton("Platform", callback_data="menu:platforms")],
        [InlineKeyboardButton("Sisa Kuota", callback_data="menu:quota"),
         InlineKeyboardButton("Beli Unlimited", callback_data="menu:buy")],
    ]
    if _is_dev(user_id):
        rows.append([InlineKeyboardButton("Status Bot", callback_data="menu:status"),
                     InlineKeyboardButton("Status VPS", callback_data="menu:vps")])
    return InlineKeyboardMarkup(rows)


def _start_text(user_id: int) -> str:
    text = "Halo! Saya bot downloader video.\n\n" + HELP_TEXT
    if _is_dev(user_id):
        text += "\n\nKamu login sebagai Dev (kuota unlimited)."
    else:
        until = _unlimited_until(user_id)
        if until:
            text += "\n\nUnlimited aktif sampai " + until.strftime("%d %b %Y %H:%M") + " WIB."
        else:
            text += f"\n\nSisa kuota gratis hari ini: {_quota_left(user_id)}/{FREE_DAILY_LIMIT}."
    return text


def _stats_text() -> str:
    _refresh_data()
    active_unlimited = sum(
        1 for u in _DATA["unlimited"] if _unlimited_until(int(u))
    )
    return (
        "Status bot\n\n"
        f"Tanggal: {_today()} (WIB)\n"
        f"Unduhan hari ini: {_DATA['total_today']}\n"
        f"Total unduhan: {_DATA['total_all']}\n"
        f"User aktif hari ini: {len(_DATA['users'])}\n"
        f"Unlimited aktif: {active_unlimited}\n"
        f"Pengguna tercatat: {len(_DATA.get('profiles', {}))} ({len(_DATA.get('groups', {}))} grup)\n"
        f"Kuota gratis: {FREE_DAILY_LIMIT}/hari"
    )


# ---------------------------------------------------------------- handlers
_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT)
_LOCKS: dict[int, asyncio.Lock] = {}


def _chat_lock(chat_id: int) -> asyncio.Lock:
    lock = _LOCKS.get(chat_id)
    if lock is None:
        lock = _LOCKS[chat_id] = asyncio.Lock()
    return lock


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    await msg.reply_text(
        _start_text(msg.from_user.id), reply_markup=_menu_keyboard(msg.from_user.id)
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    text = HELP_TEXT
    if _is_dev(msg.from_user.id):
        text += (
            "\n\nPerintah Dev:\n"
            "/stats — status bot\n"
            "/users — daftar pengguna (privat & grup)\n"
            "/give <username/id> <hari> — gratis unlimited untuk user terpilih\n"
            "/gentoken <hari> [jumlah] — buat kode redeem\n"
            "/activate <user_id> <hari> — aktifkan unlimited langsung\n"
            "/vps — status VPS (RAM/CPU/disk/service/website)"
        )
    await msg.reply_text(text)


async def cmd_vps(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    if not _is_dev(msg.from_user.id):
        await msg.reply_text("Perintah ini khusus Dev.")
        return
    await msg.reply_text(_vps_text() + "\n\n" + _services_text() + "\n\n" + _websites_text())


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    if not _is_dev(msg.from_user.id):
        await msg.reply_text("Perintah ini khusus Dev.")
        return
    await msg.reply_text(_stats_text())


async def cmd_gentoken(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    if not _is_dev(msg.from_user.id):
        await msg.reply_text("Perintah ini khusus Dev.")
        return
    args = context.args
    try:
        days = int(args[0]) if args else 0
        count = int(args[1]) if len(args) > 1 else 1
    except ValueError:
        days, count = 0, 1
    if days <= 0 or count <= 0 or count > 20:
        await msg.reply_text(
            "Pakai: /gentoken <hari> [jumlah]\nContoh: /gentoken 30 5"
        )
        return
    codes = []
    for _ in range(count):
        code = _new_token_code()
        while code in _DATA["tokens"]:
            code = _new_token_code()
        _DATA["tokens"][code] = {"days": days, "used_by": None}
        codes.append(code)
    _save_data()
    await msg.reply_text(
        f"Token Unlimited {days} hari ({count}):\n```\n"
        + "\n".join(codes)
        + "\n```",
        parse_mode="Markdown",
    )


async def cmd_redeem(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    args = context.args
    if not args:
        await msg.reply_text("Pakai: /redeem <kode>\nContoh: /redeem DL-ABC123")
        return
    code = args[0].strip().upper()
    tok = _DATA["tokens"].get(code)
    if tok is None:
        await msg.reply_text("Kode tidak ditemukan. Cek lagi kodenya.")
        return
    if tok.get("used_by"):
        await msg.reply_text("Kode ini sudah dipakai.")
        return
    expiry = _grant_unlimited(msg.from_user.id, tok["days"])
    tok["used_by"] = msg.from_user.id
    _save_data()
    await msg.reply_text(
        f"Kode diterima. Unlimited {tok['days']} hari aktif sampai "
        f"{expiry.strftime('%d %b %Y %H:%M')} WIB."
    )


async def cmd_activate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    if not _is_dev(msg.from_user.id):
        await msg.reply_text("Perintah ini khusus Dev.")
        return
    args = context.args
    try:
        target = int(args[0])
        days = int(args[1])
    except (IndexError, ValueError):
        await msg.reply_text(
            "Pakai: /activate <user_id> <hari>\nContoh: /activate 123456789 30"
        )
        return
    if days <= 0:
        await msg.reply_text("Hari harus lebih dari 0.")
        return
    expiry = _grant_unlimited(target, days)
    await msg.reply_text(
        f"Unlimited {days} hari aktif untuk {target} sampai "
        f"{expiry.strftime('%d %b %Y %H:%M')} WIB."
    )


async def cmd_users(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    if not _is_dev(msg.from_user.id):
        await msg.reply_text("Perintah ini khusus Dev.")
        return
    _refresh_data()
    profiles = _DATA.get("profiles", {})
    if not profiles:
        await msg.reply_text(
            "Belum ada pengguna tercatat. Pengguna tercatat setelah mereka chat atau download."
        )
        return
    lines = [f"Pengguna bot ({len(profiles)}):"]
    shown = 0
    for uid, prof in sorted(
        profiles.items(), key=lambda kv: kv[1].get("last", ""), reverse=True
    ):
        if shown >= 25:
            break
        name = prof.get("name") or "-"
        uname = f"@{prof['username']}" if prof.get("username") else ""
        where = "privat" if prof.get("private") else ""
        if prof.get("groups"):
            where += (" + " if where else "") + f"{len(prof['groups'])} grup"
        until = _unlimited_until(int(uid))
        if until:
            status = "Unlimited s/d " + until.strftime("%d %b %Y")
        else:
            status = f"unduh hari ini {_DATA['users'].get(uid, 0)}/{FREE_DAILY_LIMIT}"
        lines.append(f"- {name} {uname} (ID {uid}) — {where or '-'} — {status}")
        shown += 1
    if len(profiles) > shown:
        lines.append(f"...dan {len(profiles) - shown} pengguna lain.")
    groups = _DATA.get("groups", {})
    if groups:
        lines.append("")
        lines.append(f"Grup ({len(groups)}):")
        for gid, g in list(groups.items())[:10]:
            lines.append(f"- {g.get('title') or '-'} (ID {gid})")
    await msg.reply_text("\n".join(lines))


async def cmd_give(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    _track_user(msg.from_user, msg.chat)
    if not _is_dev(msg.from_user.id):
        await msg.reply_text("Perintah ini khusus Dev.")
        return
    args = context.args
    target_id = None
    target_label = ""
    days = 0
    replied = getattr(msg, "reply_to_message", None)
    if replied is not None and getattr(replied, "from_user", None) is not None:
        target_id = replied.from_user.id
        target_label = _display_name(target_id)
        try:
            days = int(args[0]) if args else 0
        except ValueError:
            days = 0
    else:
        who = args[0] if args else ""
        try:
            days = int(args[1]) if len(args) > 1 else 0
        except ValueError:
            days = 0
        if who:
            target_id, target_label = _resolve_user(who)
    if not target_id or days <= 0 or days > 3650:
        await msg.reply_text(
            "Pakai: /give <username/id> <hari> atau balas pesan user dengan /give <hari>\n"
            "Contoh: /give @nanda 365\n"
            "Hari bebas 1-3650. Kalau username tidak ketemu, minta user kirim /start dulu, "
            "atau pakai ID Telegram-nya (lihat /users)."
        )
        return
    expiry = _grant_unlimited(target_id, days)
    label = target_label or _display_name(target_id)
    await msg.reply_text(
        f"Unlimited gratis {days} hari aktif untuk {label} sampai "
        f"{expiry.strftime('%d %b %Y %H:%M')} WIB."
    )
    try:
        # Notifikasi pemberian tidak ikut hapus otomatis.
        with _keep_message():
            await context.bot.send_message(
                target_id,
                f"Kamu dapat akses Unlimited gratis {days} hari dari admin, "
                f"aktif sampai {expiry.strftime('%d %b %Y %H:%M')} WIB. Selamat mengunduh!",
            )
    except Exception:
        log.exception("gagal kirim notifikasi /give ke %s", target_id)


async def menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user = query.from_user
    _track_user(user, query.message.chat if query.message else None)
    kind = (query.data or "").split(":", 1)[1] if ":" in (query.data or "") else ""
    if kind == "help":
        text = HELP_TEXT
    elif kind == "platforms":
        text = PLATFORM_TEXT
    elif kind == "quota":
        if _is_dev(user.id):
            text = "Kamu Dev — kuota unlimited."
        elif _unlimited_until(user.id):
            text = (
                "Unlimited aktif sampai "
                + _unlimited_until(user.id).strftime("%d %b %Y %H:%M")
                + " WIB."
            )
        else:
            text = (
                f"Sisa kuota gratis hari ini: {_quota_left(user.id)}/{FREE_DAILY_LIMIT}.\n"
                "Reset tiap hari 00:00 WIB."
            )
    elif kind == "buy":
        rows = [
            [InlineKeyboardButton(f"{d} hari — {_rupiah(a)}", callback_data=f"buy:{d}")]
            for d, a in PACKAGES
        ]
        rows.append([InlineKeyboardButton("Kembali", callback_data="menu:main")])
        await query.edit_message_text(
            "Pilih paket Unlimited (akses download tanpa batas kuota harian):",
            reply_markup=InlineKeyboardMarkup(rows),
        )
        return
    elif kind == "status" and _is_dev(user.id):
        text = _stats_text()
    elif kind == "vps" and _is_dev(user.id):
        text = _vps_text() + "\n\n" + _services_text() + "\n\n" + _websites_text()
    elif kind == "main":
        text = _start_text(user.id)
    else:
        text = HELP_TEXT
    await query.edit_message_text(text, reply_markup=_menu_keyboard(user.id))


async def buy_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    user = query.from_user
    _track_user(user, query.message.chat if query.message else None)
    try:
        days = int((query.data or "").split(":", 1)[1])
    except (IndexError, ValueError):
        await query.edit_message_text("Paket tidak tersedia.", reply_markup=_menu_keyboard(user.id))
        return
    amount = dict(PACKAGES).get(days)
    if amount is None:
        await query.edit_message_text("Paket tidak tersedia.", reply_markup=_menu_keyboard(user.id))
        return
    _DATA["picks"][str(user.id)] = {"days": days, "amount": amount}
    _save_data()
    available = [m for m, p in QRIS_IMAGES.items() if p.exists()]
    if not available:
        await query.edit_message_text(
            "Pembayaran QRIS belum dipasang admin. Hubungi admin untuk pembayaran.",
            reply_markup=_menu_keyboard(user.id),
        )
        return
    rows = [
        [InlineKeyboardButton(f"QRIS {QRIS_LABELS[m]}", callback_data=f"qris:{m}:{days}")]
        for m in available
    ]
    rows.append([InlineKeyboardButton("Kembali", callback_data="menu:main")])
    await query.edit_message_text(
        f"Paket dipilih: Unlimited {days} hari ({_rupiah(amount)}).\nPilih pembayaran:",
        reply_markup=InlineKeyboardMarkup(rows),
    )


async def qris_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    _track_user(query.from_user, query.message.chat if query.message else None)
    parts = (query.data or "").split(":", 2)
    method = parts[1] if len(parts) > 1 else ""
    try:
        days = int(parts[2]) if len(parts) > 2 else 0
    except ValueError:
        days = 0
    user = query.from_user
    img = QRIS_IMAGES.get(method)
    amount = dict(PACKAGES).get(days)
    if img is None or not img.exists() or amount is None:
        await query.edit_message_text(
            "QRIS ini belum tersedia. Pilih pembayaran lain atau hubungi admin.",
            reply_markup=_menu_keyboard(user.id),
        )
        return
    _DATA["picks"][str(user.id)] = {"days": days, "amount": amount}
    _save_data()
    caption = (
        f"Paket Unlimited {days} hari — {_rupiah(amount)}\n"
        f"Bayar lewat QRIS {QRIS_LABELS[method]} di atas sesuai nominal, "
        "lalu kirim foto bukti pembayaran di chat ini.\n"
        "Setelah dicek admin, akses unlimited langsung aktif."
    )
    with img.open("rb") as f:
        # Foto QRIS tidak ikut hapus otomatis — pembeli butuh waktu bayar.
        with _keep_message():
            await query.message.reply_photo(photo=f, caption=caption)
    await query.edit_message_text(
        f"Bayar {_rupiah(amount)} lewat QRIS {QRIS_LABELS[method]} di atas, "
        "lalu kirim bukti pembayarannya di sini.",
        reply_markup=_menu_keyboard(user.id),
    )


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if msg is None or not msg.photo:
        return
    # Di grup jangan ganggu: foto hanya ditanggapi kalau bot ditag di
    # caption atau foto itu membalas pesan bot. Bukti bayar tetap di
    # chat pribadi.
    if msg.chat.type != "private":
        bot_name = (context.bot.username or "").lower()
        caption = (msg.caption or "").lower()
        tagged = bool(bot_name) and ("@" + bot_name) in caption
        reply = msg.reply_to_message
        to_bot = bool(reply and reply.from_user and reply.from_user.id == context.bot.id)
        if not tagged and not to_bot:
            return
    user = msg.from_user
    _track_user(user, msg.chat)
    pick = _DATA["picks"].get(str(user.id))
    if not pick:
        await msg.reply_text(
            "Untuk kirim bukti pembayaran, pilih dulu paket di menu "
            "Beli Unlimited (/start)."
        )
        return
    if ADMIN_ID == 0:
        await msg.reply_text("Admin belum dipasang. Coba lagi nanti.")
        return
    pay_id = secrets.token_hex(4)
    _DATA["payments"][pay_id] = {
        "buyer": user.id,
        "days": pick["days"],
        "amount": pick["amount"],
    }
    del _DATA["picks"][str(user.id)]
    _save_data()
    name = user.full_name or str(user.id)
    caption = (
        f"Bukti bayar dari {name} (ID {user.id})\n"
        f"Paket: Unlimited {pick['days']} hari — {_rupiah(pick['amount'])}\n"
        "Setujui untuk mengaktifkan unlimited."
    )
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("Setuju", callback_data=f"pay:ok:{pay_id}"),
        InlineKeyboardButton("Tolak", callback_data=f"pay:no:{pay_id}"),
    ]])
    # Bukti bayar ke Dev tidak ikut hapus otomatis — Dev bisa menyetujui berjam-jam kemudian.
    with _keep_message():
        await context.bot.send_photo(
            chat_id=ADMIN_ID,
            photo=msg.photo[-1].file_id,
            caption=caption,
            reply_markup=kb,
        )
    await msg.reply_text(
        "Bukti diterima. Menunggu dicek admin, akses aktif setelah disetujui."
    )


async def pay_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user = query.from_user
    _track_user(user, query.message.chat if query.message else None)
    if not _is_dev(user.id):
        await query.answer("Khusus Dev.", show_alert=True)
        return
    await query.answer()
    # Seluruh alur persetujuan tidak ikut hapus otomatis: bukti bayar harus
    # tetap ada untuk Dev, dan hasil (setuju/tolak) harus dibaca pembeli.
    with _keep_message():
        parts = (query.data or "").split(":", 2)
        decision = parts[1] if len(parts) > 1 else ""
        pay_id = parts[2] if len(parts) > 2 else ""
        pay = _DATA["payments"].pop(pay_id, None)
        _save_data()
        base_caption = query.message.caption or ""
        if pay is None:
            try:
                await query.edit_message_caption(caption=base_caption + "\n\n(Sudah diproses.)")
            except Exception:
                pass
            return
        buyer = pay["buyer"]
        if decision == "ok":
            expiry = _grant_unlimited(buyer, pay["days"])
            stamp = expiry.strftime("%d %b %Y %H:%M")
            try:
                await query.edit_message_caption(
                    caption=base_caption + f"\n\nDisetujui. Unlimited aktif sampai {stamp} WIB."
                )
            except Exception:
                log.exception("gagal edit caption persetujuan")
            await context.bot.send_message(
                chat_id=buyer,
                text=f"Pembayaran disetujui. Unlimited {pay['days']} hari aktif sampai {stamp} WIB. Selamat mengunduh!",
            )
        else:
            try:
                await query.edit_message_caption(caption=base_caption + "\n\nDitolak.")
            except Exception:
                log.exception("gagal edit caption penolakan")
            await context.bot.send_message(
                chat_id=buyer,
                text="Pembayaran ditolak admin. Kalau sudah bayar, hubungi admin.",
            )


async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if msg is None or not msg.text:
        return
    _track_user(msg.from_user, msg.chat)
    is_group = msg.chat.type in ("group", "supergroup")
    url = find_url(msg.text)
    mentioned, clean_text = _mentioned(msg, context.bot)
    if url is not None:
        if not is_supported(url):
            await msg.reply_text(
                "Link itu belum didukung. Yang didukung: YouTube, TikTok, "
                "Instagram, Facebook, X."
            )
            return
        if _quota_left(msg.from_user.id) <= 0:
            await msg.reply_text(
                f"Kuota gratis kamu hari ini habis ({FREE_DAILY_LIMIT} unduhan/hari).\n"
                "Beli Unlimited di /start, atau coba lagi besok (reset 00:00 WIB)."
            )
            return
        dl_id = secrets.token_hex(4)
        _prune_pending_dl()
        _PENDING_DL[dl_id] = {
            "url": url,
            "chat_id": msg.chat_id,
            "user_id": msg.from_user.id,
            "ts": time.monotonic(),
        }
        host = urlparse(url).netloc
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("360p", callback_data=f"dl:360:{dl_id}"),
             InlineKeyboardButton("720p", callback_data=f"dl:720:{dl_id}"),
             InlineKeyboardButton("1080p", callback_data=f"dl:1080:{dl_id}")],
            [InlineKeyboardButton("Otomatis", callback_data=f"dl:auto:{dl_id}"),
             InlineKeyboardButton("MP3 Audio", callback_data=f"dl:mp3:{dl_id}")],
        ])
        await msg.reply_text(
            f"Pilih kualitas untuk video ini:\n{host}",
            reply_markup=kb,
        )
        return
    if is_group:
        if not mentioned:
            return
        if not clean_text:
            await msg.reply_text(
                "Halo! Saya bot downloader video. Kirim link video di grup ini "
                "atau di chat pribadi, lalu pilih kualitasnya. Ketik /start untuk menu."
            )
            return
        await _ai_answer(msg, clean_text)
        return
    await _ai_answer(msg, msg.text)


# ---------------------------------------------------------------- pilihan kualitas
_QUALITY_LABELS = {
    "360": "360p",
    "720": "720p",
    "1080": "1080p",
    "auto": "Otomatis",
    "mp3": "MP3 Audio",
}
_PENDING_DL: dict[str, dict] = {}
_PENDING_DL_TTL = 600  # pilihan kualitas kedaluwarsa setelah 10 menit


def _prune_pending_dl() -> None:
    now = time.monotonic()
    for dl_id in [k for k, v in _PENDING_DL.items() if now - v["ts"] > _PENDING_DL_TTL]:
        del _PENDING_DL[dl_id]


async def dl_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    _track_user(query.from_user, query.message.chat if query.message else None)
    parts = (query.data or "").split(":", 2)
    choice = parts[1] if len(parts) > 1 else ""
    dl_id = parts[2] if len(parts) > 2 else ""
    pending = _PENDING_DL.get(dl_id)
    if pending is None or time.monotonic() - pending["ts"] > _PENDING_DL_TTL:
        _PENDING_DL.pop(dl_id, None)
        await query.answer("Pilihan sudah kedaluwarsa.", show_alert=True)
        await query.edit_message_text(
            "Pilihan sudah kedaluwarsa. Kirim ulang link videonya."
        )
        return
    if pending["user_id"] != query.from_user.id:
        await query.answer("Pilihan ini bukan untuk kamu.", show_alert=True)
        return
    await query.answer()
    del _PENDING_DL[dl_id]
    label = _QUALITY_LABELS.get(choice, "Otomatis")
    await query.edit_message_text(f"Mengunduh video ({label})...")
    async with _chat_lock(query.message.chat_id):
        await _process(query.message, pending["url"], choice, status=query.message)


async def _process(msg, url: str, quality: str = "auto", status=None) -> None:
    if status is None:
        status = await msg.reply_text("Mengunduh video...")
    path = None
    try:
        async with _SEMAPHORE:
            await msg.chat.send_action(ChatAction.UPLOAD_VIDEO)
            path, info = await asyncio.to_thread(download_video, url, quality)
        size = path.stat().st_size
        if size > TELEGRAM_SEND_LIMIT:
            size_mb = size / (1024 * 1024)
            await status.edit_text(
                f"Video terlalu besar ({size_mb:.0f} MB). "
                "Batas kirim bot Telegram 50 MB."
            )
            return
        title = (info.get("title") or "Video").strip()
        uploader = (info.get("uploader") or "").strip()
        await status.edit_text("Mengirim...")
        if quality == "mp3":
            duration = info.get("duration")
            await msg.chat.send_action(ChatAction.UPLOAD_DOCUMENT)
            with path.open("rb") as f:
                await msg.reply_audio(
                    audio=f,
                    title=title[:64],
                    performer=uploader[:64] or None,
                    duration=int(duration) if duration else None,
                    read_timeout=180,
                    write_timeout=180,
                )
        else:
            caption = title + (f"\n{uploader}" if uploader else "")
            await msg.chat.send_action(ChatAction.UPLOAD_VIDEO)
            with path.open("rb") as f:
                await msg.reply_video(
                    video=f,
                    caption=caption[:1024],
                    supports_streaming=True,
                    read_timeout=180,
                    write_timeout=180,
                )
        await status.delete()
        _record_download(msg.from_user.id)
    except yt_dlp.utils.DownloadError as e:
        log.warning("download gagal %s: %s", url, e)
        err = str(e)
        if "max-filesize" in err or "larger than max" in err:
            text = (
                f"Video terlalu besar (batas {MAX_FILE_MB} MB). "
                "Coba kualitas lebih rendah (360p / Otomatis) atau link lain yang lebih pendek."
            )
        elif "private" in err.lower() or "login required" in err.lower():
            text = "Video ini privat / butuh login, tidak bisa diunduh."
        elif "cookies" in err.lower():
            text = ("Facebook membatasi unduhan link ini. Coba kirim link "
                    "reel/video langsungnya, bukan link share.")
        else:
            text = (
                "Gagal mengunduh video ini. Mungkin link sudah dihapus, "
                "privat, atau platformnya membatasi."
            )
        await status.edit_text(text)
    except Exception:
        log.exception("error proses %s", url)
        await status.edit_text("Terjadi kesalahan saat mengunduh. Coba lagi nanti.")
    finally:
        if path is not None:
            shutil.rmtree(path.parent, ignore_errors=True)


# ---------------------------------------------------------------- main
def main() -> None:
    if not TOKEN:
        raise SystemExit(
            "TELEGRAM_BOT_TOKEN belum diisi. Isi di environment atau file .env "
            "(lihat .env.example)."
        )
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    _cleanup_stale_downloads()
    app = Application.builder().token(TOKEN).post_init(_post_init).build()
    _install_autodelete(app)
    app.add_error_handler(_error_handler)
    app.add_handler(CommandHandler(["start", "bantuan"], cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("vps", cmd_vps))
    app.add_handler(CommandHandler("users", cmd_users))
    app.add_handler(CommandHandler("give", cmd_give))
    app.add_handler(CommandHandler("gentoken", cmd_gentoken))
    app.add_handler(CommandHandler("redeem", cmd_redeem))
    app.add_handler(CommandHandler("activate", cmd_activate))
    app.add_handler(CallbackQueryHandler(menu_callback, pattern=r"^menu:"))
    app.add_handler(CallbackQueryHandler(buy_callback, pattern=r"^buy:"))
    app.add_handler(CallbackQueryHandler(qris_callback, pattern=r"^qris:"))
    app.add_handler(CallbackQueryHandler(pay_callback, pattern=r"^pay:"))
    app.add_handler(CallbackQueryHandler(dl_callback, pattern=r"^dl:"))
    app.add_handler(MessageHandler(filters.PHOTO & ~filters.COMMAND, handle_photo))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_link))
    log.info(
        "Bot jalan. Batas file %d MB, konkurensi %d, gratis %d/hari.",
        MAX_FILE_MB, MAX_CONCURRENT, FREE_DAILY_LIMIT,
    )
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
