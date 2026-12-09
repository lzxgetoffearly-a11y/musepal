#!/bin/bash
# One-time (and re-runnable) server setup for multi-developer deploys. Run as root by Zhixiang only,
# e.g. through SSM Run Command (AWS-RunShellScript), from an unpacked copy of deploy/server/.
#   - installs /usr/local/sbin/musepal-ops (root-owned) and the two systemd units
#   - creates the staging user/folders/config
#   - moves production from the old fixed folder (/opt/musepal/cloud) to releases + "current" symlink,
#     then deploys the given commit to prod and staging.
# The old /opt/musepal/cloud folder is left in place untouched as a last-resort fallback.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
REF=${1:-main}
command -v git >/dev/null || { apt-get update -q && apt-get install -y -q git; }
install -o root -g root -m 755 "$HERE/musepal-ops" /usr/local/sbin/musepal-ops
id musepal-staging >/dev/null 2>&1 || useradd -r -M -d /opt/musepal-staging -s /usr/sbin/nologin musepal-staging
mkdir -p /opt/musepal/releases /opt/musepal-staging/releases /opt/musepal-staging/data /opt/musepal-venvs
chown musepal-staging:musepal-staging /opt/musepal-staging/data
chmod 750 /opt/musepal-staging/data /opt/musepal/data
install -o root -g root -m 644 "$HERE/staging.env" /etc/musepal/staging.env
# Python envs are built fresh per requirements.txt hash under /opt/musepal-venvs (world-readable),
# so staging never needs access to /opt/musepal (which stays 750, production only).
install -o root -g root -m 644 "$HERE/musepal.service" /etc/systemd/system/musepal.service
install -o root -g root -m 644 "$HERE/musepal-staging.service" /etc/systemd/system/musepal-staging.service
systemctl daemon-reload
systemctl enable -q musepal musepal-staging
/usr/local/sbin/musepal-ops deploy prod "$REF"
/usr/local/sbin/musepal-ops deploy staging "$REF"
/usr/local/sbin/musepal-ops status
