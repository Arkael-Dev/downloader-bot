# Arkael Downloader Bot

Bot Telegram untuk mengunduh video. Kirim link video, bot mengunduhnya
lalu mengirim videonya kembali ke chat.

Didukung:

- YouTube (termasuk Shorts)
- TikTok
- Instagram (Reels & postingan)
- Facebook (termasuk Reels)
- X / Twitter

## Cara pakai

1. Cari bot di Telegram, tekan `/start`.
2. Kirim link video. Tunggu bot mengunduh lalu mengirim videonya.

## Pasang di VPS

1. Buat bot di [@BotFather](https://t.me/BotFather) (`/newbot`), simpan tokennya.
   Token JANGAN ditulis di chat atau di-commit ke repo.
2. Di VPS (Debian/Ubuntu, sebagai root):

   ```bash
   curl -sSL https://raw.githubusercontent.com/Arkael-Dev/downloader-bot/main/install.sh -o /tmp/install-downloader.sh
   bash /tmp/install-downloader.sh
   ```

   `install.sh` akan: pasang Python + ffmpeg, clone repo ke
   `/opt/downloader-bot`, buat virtualenv, pasang dependency, lalu minta
   token bot dan mengaktifkan service `downloader`.
3. Cek status:

   ```bash
   systemctl status downloader
   journalctl -u downloader -f
   ```

Update kode di VPS:

```bash
cd /opt/downloader-bot && git pull && systemctl restart downloader
```

## Konfigurasi

Salin `.env.example` ke `.env` lalu isi:

| Variabel | Isi | Default |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | Token bot dari @BotFather | (wajib) |
| `MAX_FILE_MB` | Batas ukuran video yang diunduh (MB) | `48` |
| `MAX_CONCURRENT` | Berapa unduhan jalan bersamaan | `3` |
| `DOWNLOAD_DIR` | Folder kerja unduhan sementara | `/tmp/arkael-dl` |

## Batasan

- **Batas kirim bot Telegram 50 MB.** Video di atas itu tidak bisa
  dikirim bot, walau berhasil diunduh. Bot akan memberi tahu.
- **Instagram / Facebook kadang butuh login.** Untuk video yang minta
  login, taruh file `cookies.txt` (ekspor dari browser) di folder bot,
  lalu restart service. Tanpa cookies, video publik umumnya tetap bisa.
- Kualitas video dibatasi 720p supaya ukuran tetap di bawah batas kirim.
- Unduh hanya video yang memang boleh diunduh / milik sendiri / publik.
  Hormati hak cipta dan aturan platform.

## Troubleshooting

- **Bot tidak membalas:** cek token di `.env` benar, lalu
  `systemctl status downloader` dan `journalctl -u downloader -n 50`.
- **Download gagal terus:** update yt-dlp —
  `/opt/downloader-bot/.venv/bin/pip install -U yt-dlp` lalu restart.
- **Video terlalu besar:** batas 50 MB dari Telegram, bukan dari bot.
  Coba link lain yang lebih pendek.
- **FFmpeg tidak ada:** bot butuh ffmpeg untuk menggabung video+audio.
  `apt install -y ffmpeg` lalu restart service.
