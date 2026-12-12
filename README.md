# Arkael Downloader Bot

Bot Telegram untuk mengunduh video. Kirim link video, bot mengunduhnya
lalu mengirim videonya kembali ke chat.

Lisensi: GPL-3.0 (lihat `LICENSE`).

Didukung:

- YouTube (termasuk Shorts)
- TikTok
- Instagram (Reels & postingan)
- Facebook (termasuk Reels)
- X / Twitter

## Cara pakai

1. Cari bot di Telegram, tekan `/start`.
2. Menu muncul: Cara Pakai, Platform, Sisa Kuota, Beli Unlimited.
3. Kirim link video, lalu pilih kualitas: 360p, 720p, 1080p,
   Otomatis, atau MP3 (audio saja). Bot mengunduh sesuai pilihan
   lalu mengirim hasilnya.

## Balasan otomatis (Arkael AI) & grup

- Di chat pribadi, bot menjawab pertanyaan apa pun (soal pembayaran,
  kuota, cara pakai) lewat Arkael AI — tanpa kunci, memakai kuota
  gratis Arkael AI. AI tidak pernah mengklaim pembayaran disetujui;
  aktivasi tetap oleh admin setelah bukti dicek.
- Di grup, bot menjawab kalau di-tag (`@namabot ...`) dan bisa
  mengunduh link video yang dikirim di grup. Supaya bot melihat link
  di grup tanpa harus di-tag, matikan privacy mode di @BotFather
  (`/setprivacy` → Disable).

## Kuota gratis & Unlimited

- User biasa gratis **5 unduhan per hari** (reset 00:00 WIB).
- **Unlimited** (download tanpa batas kuota harian, berdasarkan hari)
  bisa didapat tiga cara:
  1. **Beli lewat bot (QRIS):** menu Beli Unlimited → pilih paket →
     bayar lewat QRIS → kirim foto bukti pembayaran di chat. Bukti
     diteruskan ke Dev, Dev tekan Setuju, akses langsung aktif.
  2. **Tukar kode token:** `/redeem DL-XXXXXX`. Kode dibuat Dev dengan
     `/gentoken <hari> [jumlah]`, contoh: `/gentoken 30 5`.
  3. **Diaktifkan langsung Dev:** `/activate <user_id> <hari>`.
  4. **Gratis untuk user terpilih:** `/give <username/id> <hari>` — Dev
     memberi unlimited gratis ke user tertentu (mis. keluarga), hari
     bebas 1-3650. Bisa juga dengan membalas pesan user itu di grup
     lalu `/give <hari>`. User yang diberi langsung dapat DM pemberitahuan.
- Dev (ID di `ADMIN_ID`) kuota unlimited dan bisa melihat statistik
  dengan `/stats` atau tombol Status Bot di menu. Daftar pengguna
  (privat & grup) khusus Dev: `/users` — nama, username, ID, tempat
  (privat/grup), dan status unlimited. Pengguna tercatat setelah
  mereka chat atau download dengan bot.

## Perintah Dev

Semua khusus Dev (di chat privat Dev): `/stats`, `/users`,
`/give <username/id> <hari>`, `/gentoken <hari> [jumlah]`,
`/activate <user_id> <hari>`. Daftar lengkap juga muncul di `/help`
saat Dev yang membukanya.

Untuk pembayaran QRIS, taruh gambar QR QRIS sebagai
`qris-shopeepay.jpg` dan `qris-gopay.jpg` di folder bot
(`/opt/downloader-bot/`) lalu restart service. Pembeli memilih
ShopeePay atau GoPay di menu Beli Unlimited, bayar lewat QR yang
tampil, lalu kirim screenshot bukti transfer di chat — sama seperti
di web. Bukti diteruskan ke Dev untuk disetujui. Tanpa file QR itu,
menu Beli Unlimited memberi tahu user untuk hubungi admin.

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
| `ADMIN_ID` | ID Telegram Dev/admin (angka, dari @userinfobot) | (kosong) |
| `MAX_FILE_MB` | Batas ukuran video yang diunduh (MB) | `48` |
| `MAX_CONCURRENT` | Berapa unduhan jalan bersamaan | `3` |
| `DOWNLOAD_DIR` | Folder kerja unduhan sementara | `/tmp/arkael-dl` |
| `FREE_DAILY_LIMIT` | Unduhan gratis per hari (user biasa) | `5` |
| `AUTO_DELETE_MINUTES` | Pesan bot terhapus otomatis setelah sekian menit (`0` = mati) | `5` |
| `MONITOR_SERVICES` | Service systemd yang dipantau (khusus Dev) | `keyboxer,downloader` |
| `MONITOR_WEBSITES` | Website yang dipantau (khusus Dev), dipisah koma | `https://arkaelcliper.us.ci/,https://arkaelai.us.ci/` |
| `WEBSITE_TIMEOUT` | Timeout cek website (detik) | `15` |
| `MONITOR_INTERVAL` | Interval cek monitor VPS (detik) | `300` |
| `DISK_ALERT_PCT` | Ambang alert disk penuh (%) | `90` |
| `RAM_ALERT_PCT` | Ambang alert RAM penuh (%) | `90` |
| `PACKAGES` | Paket Unlimited `hari:harga`, dipisah koma | `1:10000,3:20000,7:35000,14:45000,30:50000` |
| `QRIS_SHOPEEPAY` | Gambar QRIS ShopeePay | `qris-shopeepay.jpg` |
| `QRIS_GOPAY` | Gambar QRIS GoPay | `qris-gopay.jpg` |
| `ARKAEL_AI_URL` | Endpoint Arkael AI (OpenAI-compatible) | `https://arkaelcliper.us.ci/v1/chat/completions` |
| `ARKAEL_AI_MODEL` | Model Arkael AI untuk balasan | `arkael-ai` |
| `ARKAEL_API_KEY` | Kunci API Arkael AI (opsional, kosong = gratis) | (kosong) |

Data kuota, unlimited, token, dan pembayaran tersimpan di
`data/usage.json` (tidak di-commit).

## Batasan

- **Batas kirim bot Telegram 50 MB.** Video di atas itu tidak bisa
  dikirim bot, walau berhasil diunduh. Bot akan memberi tahu.
  Khusus 1080p, video panjang hampir pasti melebihi batas — pilih
  720p / 360p / Otomatis untuk video panjang.
- Kualitas Otomatis = kualitas terbaik sampai 720p.
- **Hapus otomatis.** Pesan bot terhapus sendiri setelah 5 menit
  (`AUTO_DELETE_MINUTES`, `0` = mati) supaya chat tidak penuh — simpan
  dulu video/keybox yang dikirim sebelum hilang. Pesan pembayaran
  (foto QRIS, bukti bayar ke Dev, hasil setuju/tolak, notifikasi `/give`)
  tidak ikut terhapus.
- **Monitor VPS (khusus Dev).** Perintah `/vps` (atau tombol Status VPS
  di menu) menampilkan RAM, CPU load, disk, uptime, status service
  (`MONITOR_SERVICES`), dan status website (`MONITOR_WEBSITES`:
  Arkael Clipper dan Arkael AI). Bot mengecek tiap 5 menit dan mengirim
  alert ke Dev kalau ada service yang mati, website yang down,
  disk/RAM hampir penuh, plus kabar kalau sudah pulih lagi. Alert tidak
  ikut hapus otomatis.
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
