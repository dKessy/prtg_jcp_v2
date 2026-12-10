#!/usr/bin/env bash
# Installation du Moniteur PRTG JCP sur Debian 12 / 13.
#
#   sudo git clone https://github.com/dKessy/prtg_jcp_v2 /opt/prtg-jcp
#   cd /opt/prtg-jcp && sudo bash deploy/install.sh
#
# Options (variables d'environnement) :
#   SERVER_NAME=moniteur.exemple.local   nom ou IP du site (défaut : _ = toute adresse)
#   SITE_USER=admin SITE_PASSWORD=...    protège le site par mot de passe
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE_USER=prtgjcp
WEB_DIR=/var/www/prtg-jcp
SERVER_NAME="${SERVER_NAME:-_}"
NODE_MIN_MAJOR=20

step() { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m[!] %s\033[0m\n' "$*"; }

[ "$(id -u)" -eq 0 ] || { echo "Lancez ce script avec sudo."; exit 1; }
[ -f "$APP_DIR/backup/main.py" ] || { echo "Dossier du projet introuvable ($APP_DIR)."; exit 1; }

step "Paquets système"
apt-get update -qq
apt-get install -y -qq --no-install-recommends nginx python3 python3-venv git curl ca-certificates openssl >/dev/null

# Vite 8 demande Node 20.19+ ; Debian 12 fournit Node 18 -> dépôt officiel NodeSource (Node 22)
node_ok() {
  command -v node >/dev/null || return 1
  node -e 'const [a,b]=process.versions.node.split(".").map(Number);process.exit(a>22||(a===22&&b>=12)||(a===20&&b>=19)||(a===21)?0:1)'
}
if ! node_ok; then
  step "Installation de Node.js 22 (NodeSource)"
  curl -fsSL https://deb.nodesource.com/setup_22.x | bash - >/dev/null
  apt-get install -y -qq --no-install-recommends nodejs >/dev/null
fi
echo "Node $(node -v), npm $(npm -v)"

step "Utilisateur de service ($SERVICE_USER)"
id "$SERVICE_USER" >/dev/null 2>&1 || useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin "$SERVICE_USER"

step "Backend Python"
python3 -m venv "$APP_DIR/backup/.venv"
"$APP_DIR/backup/.venv/bin/pip" install -q --upgrade pip
"$APP_DIR/backup/.venv/bin/pip" install -q -r "$APP_DIR/backup/requirements.txt"

ENV_FILE="$APP_DIR/backup/.env"
if [ ! -f "$ENV_FILE" ]; then
  cp "$APP_DIR/backup/.env.example" "$ENV_FILE"
  warn "backup/.env créé à partir de .env.example : mettez-y votre PRTG_TOKEN (nano $ENV_FILE)"
fi
# le token n'est lisible que par le service
chown "$SERVICE_USER:$SERVICE_USER" "$ENV_FILE"
chmod 600 "$ENV_FILE"

step "Compilation du site"
cd "$APP_DIR/site-prtg"
npm ci --no-audit --no-fund --loglevel=error
npm run build --silent
mkdir -p "$WEB_DIR"
rm -rf "${WEB_DIR:?}"/*
cp -r dist/. "$WEB_DIR/"
chown -R www-data:www-data "$WEB_DIR"

step "Service systemd"
sed "s#__APP_DIR__#$APP_DIR#g" "$APP_DIR/deploy/prtg-jcp.service" > /etc/systemd/system/prtg-jcp.service
systemctl daemon-reload
systemctl enable --now prtg-jcp >/dev/null
systemctl restart prtg-jcp

step "nginx"
sed "s#__SERVER_NAME__#$SERVER_NAME#g" "$APP_DIR/deploy/nginx-prtg-jcp.conf" > /etc/nginx/sites-available/prtg-jcp
if [ -n "${SITE_PASSWORD:-}" ]; then
  SITE_USER="${SITE_USER:-admin}"
  printf '%s:%s\n' "$SITE_USER" "$(openssl passwd -apr1 "$SITE_PASSWORD")" > /etc/nginx/prtg-jcp.htpasswd
  chown root:www-data /etc/nginx/prtg-jcp.htpasswd
  chmod 640 /etc/nginx/prtg-jcp.htpasswd
  sed -i 's/#AUTH //' /etc/nginx/sites-available/prtg-jcp
  echo "Mot de passe activé pour l'utilisateur « $SITE_USER »."
fi
ln -sf /etc/nginx/sites-available/prtg-jcp /etc/nginx/sites-enabled/prtg-jcp
rm -f /etc/nginx/sites-enabled/default
nginx -t -q
systemctl reload nginx

step "Vérifications"
sleep 2
if curl -fsS http://127.0.0.1:8000/api/health >/dev/null; then echo "Backend : OK"; else warn "Backend ne répond pas : journalctl -u prtg-jcp -n 50"; fi
PRTG_URL="$(grep -E '^PRTG_URL=' "$ENV_FILE" | cut -d= -f2- | tr -d ' "' || true)"
if [ -n "$PRTG_URL" ]; then
  if curl -ks -o /dev/null --max-time 8 "$PRTG_URL"; then echo "PRTG joignable : $PRTG_URL"; else warn "PRTG injoignable depuis cette VM ($PRTG_URL) : vérifiez le réseau / VPN"; fi
fi
IP="$(hostname -I | awk '{print $1}')"
printf '\n\033[1;32mTerminé.\033[0m Site : http://%s/   (démo : http://%s/?demo)\n' "${SERVER_NAME/#_/$IP}" "${SERVER_NAME/#_/$IP}"
