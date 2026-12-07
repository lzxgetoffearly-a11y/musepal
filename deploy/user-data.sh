#!/bin/bash
# EC2 first boot: system packages + Caddy. App code is copied in by deploy/deploy.sh.
set -eux
apt-get update
apt-get install -y python3-venv python3-dev build-essential libsndfile1 ffmpeg debian-keyring debian-archive-keyring apt-transport-https curl
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
apt-get update && apt-get install -y caddy
useradd -r -m -d /opt/musepal -s /usr/sbin/nologin musepal || true
fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile && echo '/swapfile none swap sw 0 0' >> /etc/fstab
touch /var/lib/cloud/instance/musepal-ready
