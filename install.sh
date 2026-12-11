#!/usr/bin/env bash
# Pasang Arkael Downloader Bot di VPS (Debian/Ubuntu).
# Jalankan sebagai root di VPS. Token bot diminta di tengah jalan,
# atau isi nanti di /opt/downloader-bot/.env lalu restart service.
set -euo pipefail

REPO_URL="https://github.com/Arkael-Dev/downloader-bot"
DIR="/opt/downloader-bot"

apt-get update -y
apt-get install -y python3 python3-venv ffmpeg git

if [ -d "$DIR/.git" ]; then
  git -C "$DIR" pull --ff-only
else
  git clone "$REPO_URL" "$DIR"
fi

python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/pip" install -U pip
"$DIR/.venv/bin/pip" install -r "$DIR/requirements.txt"

if [ ! -f "$DIR/.env" ]; then
  cp "$DIR/.env.example" "$DIR/.env"
  read -r -p "Token bot Telegram dari @BotFather (kosongkan bila belum ada): " TOKEN
  if [ -n "$TOKEN" ]; then
    grep -v '^TELEGRAM_BOT_TOKEN=' "$DIR/.env" > "$DIR/.env.tmp" && mv "$DIR/.env.tmp" "$DIR/.env"
    printf 'TELEGRAM_BOT_TOKEN=%s\n' "$TOKEN" >> "$DIR/.env"
  fi
  read -r -p "ID Telegram Dev/admin (angka, kosongkan bila belum ada): " ADMINID
  if [ -n "$ADMINID" ]; then
    grep -v '^ADMIN_ID=' "$DIR/.env" > "$DIR/.env.tmp" && mv "$DIR/.env.tmp" "$DIR/.env"
    printf 'ADMIN_ID=%s\n' "$ADMINID" >> "$DIR/.env"
  fi
fi

cp "$DIR/downloader.service" /etc/systemd/system/downloader.service
systemctl daemon-reload
systemctl enable downloader

if grep -q '^TELEGRAM_BOT_TOKEN=.\+' "$DIR/.env"; then
  systemctl restart downloader
  sleep 2
  systemctl is-active downloader
else
  echo "Token belum diisi. Isi TELEGRAM_BOT_TOKEN di $DIR/.env, lalu jalankan:"
  echo "  systemctl restart downloader"
fi
