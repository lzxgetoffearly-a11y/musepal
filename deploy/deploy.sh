#!/bin/bash
# Copy code to the EC2 server and (re)start it. Usage: deploy/deploy.sh   (from the musepal folder)
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f deploy/deploy.env ] && [ -f deploy/musepal.env ] || { echo "copy deploy/*.env.example to deploy/*.env first"; exit 1; }
source deploy/deploy.env
HOST=$DEPLOY_HOST
KEY=${DEPLOY_KEY/#\~/$HOME}
SSH="ssh -i $KEY -o StrictHostKeyChecking=accept-new"
tar czf /tmp/musepal-code.tgz --exclude='.venv' --exclude='.env' --exclude='out' --exclude='data' \
  --exclude='__pycache__' --exclude='hums' --exclude='*.env' cloud/musepal cloud/server cloud/mock_server cloud/requirements.txt deploy app/web
scp -i $KEY /tmp/musepal-code.tgz deploy/musepal.env $HOST:/tmp/
$SSH $HOST 'set -e
  test -f /var/lib/cloud/instance/musepal-ready || { echo "first-boot setup still running"; exit 1; }
  sudo tar xzf /tmp/musepal-code.tgz -C /opt/musepal
  sudo mkdir -p /opt/musepal/data && sudo chown -R musepal:musepal /opt/musepal
  sudo -u musepal bash -c "cd /opt/musepal/cloud && [ -d .venv ] || python3 -m venv .venv; .venv/bin/pip install -q -r requirements.txt"
  sudo install -D -m 600 -o root -g root /tmp/musepal.env /etc/musepal/musepal.env && rm /tmp/musepal.env
  sudo mkdir -p /etc/systemd/system/caddy.service.d
  printf "[Service]\nEnvironmentFile=/etc/musepal/musepal.env\n" | sudo tee /etc/systemd/system/caddy.service.d/musepal.conf >/dev/null
  sudo cp /opt/musepal/deploy/musepal.service /etc/systemd/system/ && sudo systemctl daemon-reload
  sudo systemctl enable -q musepal && sudo systemctl restart musepal
  sudo cp /opt/musepal/deploy/Caddyfile /etc/caddy/Caddyfile && sudo systemctl daemon-reload && sudo systemctl restart caddy
  sleep 3; curl -s localhost:8000/healthz; echo'
