#!/usr/bin/env python3
"""
Arkael Downloader Bot — bot Telegram untuk mengunduh video.

Kirim link video dari YouTube, TikTok, Instagram, Facebook, atau X,
bot akan mengunduhnya lalu mengirim videonya kembali ke chat.

Jalankan:
    TELEGRAM_BOT_TOKEN=xxx python3 bot.py
atau isi file .env (lihat .env.example) lalu:
    python3 bot.py
"""
import asyncio
import logging
import os
import re
import shutil
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import yt_dlp
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)


def _load_dotenv(path: Path = Path(".env")) -> None:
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
MAX_FILE_MB = int(os.environ.get("MAX_FILE_MB", "48"))
MAX_BYTES = MAX_FILE_MB * 1024 * 1024
TELEGRAM_SEND_LIMIT = 50 * 1024 * 1024  # batas kirim file Bot API: 50 MB
MAX_CONCURRENT = int(os.environ.get("MAX_CONCURRENT", "3"))
DOWNLOAD_DIR = Path(os.environ.get("DOWNLOAD_DIR", tempfile.gettempdir())) / "arkael-dl"

SUPPORTED_HOSTS = (
    "youtube.com", "youtu.be", "tiktok.com",
    "instagram.com", "facebook.com", "fb.watch",
    "x.com", "twitter.com",
)

URL_RE = re.compile(r"https?://[^\s]+")

HELP_TEXT = (
    "Kirim link video, saya unduhkan.\n\n"
    "Didukung:\n"
    "- YouTube (termasuk Shorts)\n"
    "- TikTok\n"
    "- Instagram (Reels & postingan)\n"
    "- Facebook (termasuk Reels)\n"
    "- X / Twitter\n\n"
    f"Batas ukuran video: {MAX_FILE_MB} MB (batas kirim bot Telegram 50 MB).\n"
    "Kalau video terlalu besar, coba link lain yang lebih pendek."
)

START_TEXT = "Halo! Saya bot downloader video.\n\n" + HELP_TEXT

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("downloader-bot")


# ---------------------------------------------------------------- helpers
def find_url(text: str) -> str | None:
    """Ambil URL pertama dari teks."""
    m = URL_RE.search(text or "")
    return m.group(0).rstrip(").,") if m else None


def is_supported(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return any(h in host for h in SUPPORTED_HOSTS)


def _ydl_opts(out_dir: Path) -> dict:
    opts = {
        "format": "bestvideo[height<=720]+bestaudio/best[height<=720]/best",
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
    cookies = Path("cookies.txt")
    if cookies.exists():
        opts["cookiefile"] = str(cookies)
    return opts


def download_video(url: str) -> tuple[Path, dict]:
    """Unduh satu video. Jalankan di thread terpisah.

    Kembalikan (path file, info yt-dlp). Folder temp dibuat di dalam
    DOWNLOAD_DIR dan wajib dihapus pemanggil setelah file dikirim.
    """
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="dl-", dir=DOWNLOAD_DIR))
    try:
        with yt_dlp.YoutubeDL(_ydl_opts(tmp)) as ydl:
            info = ydl.extract_info(url, download=True)
        files = [p for p in tmp.iterdir() if p.is_file()]
        if not files:
            raise RuntimeError("tidak ada file hasil unduhan")
        path = max(files, key=lambda p: p.stat().st_size)
        return path, info
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


# ---------------------------------------------------------------- handlers
_SEMAPHORE = asyncio.Semaphore(MAX_CONCURRENT)
_LOCKS: dict[int, asyncio.Lock] = {}


def _chat_lock(chat_id: int) -> asyncio.Lock:
    lock = _LOCKS.get(chat_id)
    if lock is None:
        lock = _LOCKS[chat_id] = asyncio.Lock()
    return lock


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(START_TEXT)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(HELP_TEXT)


async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.message
    if msg is None or not msg.text:
        return
    url = find_url(msg.text)
    if url is None:
        await msg.reply_text(
            "Kirim link video (YouTube, TikTok, Instagram, Facebook, atau X).\n"
            "Ketik /help untuk daftar lengkap."
        )
        return
    if not is_supported(url):
        await msg.reply_text(
            "Link itu belum didukung. Yang didukung: YouTube, TikTok, "
            "Instagram, Facebook, X."
        )
        return
    async with _chat_lock(msg.chat_id):
        await _process(update, url)


async def _process(update: Update, url: str) -> None:
    msg = update.message
    status = await msg.reply_text("Mengunduh video...")
    path = None
    try:
        async with _SEMAPHORE:
            await msg.chat.send_action(ChatAction.UPLOAD_VIDEO)
            path, info = await asyncio.to_thread(download_video, url)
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
        caption = title + (f"\n{uploader}" if uploader else "")
        await status.edit_text("Mengirim video...")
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
    except yt_dlp.utils.DownloadError as e:
        log.warning("download gagal %s: %s", url, e)
        err = str(e)
        if "max-filesize" in err or "larger than max" in err:
            text = (
                f"Video terlalu besar (batas {MAX_FILE_MB} MB). "
                "Coba link lain yang lebih pendek."
            )
        elif "Private" in err or "login required" in err or "cookies" in err.lower():
            text = "Video ini butuh login / privat, tidak bisa diunduh tanpa cookies."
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
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler(["start", "bantuan"], cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_link))
    log.info(
        "Bot jalan. Batas file %d MB, konkurensi %d.", MAX_FILE_MB, MAX_CONCURRENT
    )
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
