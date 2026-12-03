#!/usr/bin/env bash
# One-command CloudPulse install on a fresh Ubuntu 22.04/24.04 server.
#   curl -fsSL https://raw.githubusercontent.com/kiran-ys/CloudPulse/main/deploy/setup-vm.sh | bash
# Optional: DOMAIN=monitor.example.com bash setup-vm.sh
set -euo pipefail

REPO="${REPO:-https://github.com/kiran-ys/CloudPulse.git}"
DIR="$HOME/cloudpulse"

echo "==> Installing Docker and git"
if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sudo sh
fi
sudo apt-get install -y -qq git curl >/dev/null
sudo usermod -aG docker "$USER" || true

echo "==> Getting the code"
if [ -d "$DIR/.git" ]; then git -C "$DIR" pull --ff-only; else git clone "$REPO" "$DIR"; fi
cd "$DIR"

if [ ! -f .env ]; then
  echo "==> Creating .env with a generated password"
  PASS=$(openssl rand -base64 18 | tr -d '/+=')
  cp .env.example .env
  sed -i "s|^CLOUDPULSE_PASSWORD=.*|CLOUDPULSE_PASSWORD=$PASS|" .env
  sed -i "s|^CLOUDPULSE_SECRET=.*|CLOUDPULSE_SECRET=$(openssl rand -hex 32)|" .env
  sed -i "s|^CLOUDPULSE_AGENT_KEY=.*|CLOUDPULSE_AGENT_KEY=$(openssl rand -hex 16)|" .env
  sed -i "s|^DOMAIN=.*|DOMAIN=${DOMAIN:-:80}|" .env
  chmod 600 .env
  NEW_PASS=1
fi

if command -v ufw >/dev/null && sudo ufw status | grep -q active; then
  sudo ufw allow 80/tcp && sudo ufw allow 443/tcp
fi

echo "==> Starting CloudPulse"
sudo docker compose -f docker-compose.prod.yml up -d --build

echo "==> Waiting for health check"
for i in $(seq 30); do curl -fs http://127.0.0.1:8080/api/health >/dev/null && break; sleep 2; done
curl -fs http://127.0.0.1:8080/api/health && echo

IP=$(curl -fs https://api.ipify.org || hostname -I | awk '{print $1}')
DOM=$(grep "^DOMAIN=" .env | cut -d= -f2)
if [ "$DOM" = ":80" ]; then DOM=""; fi
echo
echo "CloudPulse is running:  ${DOM:+https://$DOM}${DOM:-http://$IP}"
echo "Username: $(grep '^CLOUDPULSE_USER=' .env | cut -d= -f2)"
if [ "${NEW_PASS:-}" = 1 ]; then echo "Password: $PASS   (stored in $DIR/.env)"; fi
