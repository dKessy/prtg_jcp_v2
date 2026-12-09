#!/usr/bin/env bash
# Mise à jour du Moniteur PRTG JCP :  cd /opt/prtg-jcp && sudo bash deploy/update.sh
set -euo pipefail
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WEB_DIR=/var/www/prtg-jcp
[ "$(id -u)" -eq 0 ] || { echo "Lancez ce script avec sudo."; exit 1; }

cd "$APP_DIR"
git config --global --add safe.directory "$APP_DIR" 2>/dev/null || true
echo "==> Récupération du code"
git pull --ff-only

echo "==> Backend"
"$APP_DIR/backup/.venv/bin/pip" install -q -r backup/requirements.txt

echo "==> Site"
cd site-prtg
npm ci --no-audit --no-fund --loglevel=error
npm run build --silent
rm -rf "${WEB_DIR:?}"/*
cp -r dist/. "$WEB_DIR/"
chown -R www-data:www-data "$WEB_DIR"

echo "==> Redémarrage"
systemctl restart prtg-jcp
sleep 2
curl -fsS http://127.0.0.1:8000/api/health >/dev/null && echo "Backend : OK" || echo "Backend ne répond pas : journalctl -u prtg-jcp -n 50"
