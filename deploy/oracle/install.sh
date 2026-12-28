#!/usr/bin/env bash
# Set up Trabot on a fresh Ubuntu 24.04 server (Oracle Always Free, Arm or x86).
# Safe to run again: it keeps settings and data.
#   sudo bash install.sh
# Options (environment): TRABOT_BRANCH=main  TRABOT_SEARXNG=yes  TRABOT_TAILSCALE=yes
set -euo pipefail
umask 022
cd /  # the service users cannot read the caller's home folder

REPO=${TRABOT_REPO:-https://github.com/Rahul9715/Trabot.git}
BRANCH=${TRABOT_BRANCH:-main}
NODE_MAJOR=22

[ "$(id -u)" = 0 ] || { echo "Run this with sudo." >&2; exit 1; }
. /etc/os-release
if [ "${ID:-}" != ubuntu ] || [ "${VERSION_ID%%.*}" -lt 24 ]; then echo "This needs Ubuntu 24.04 or newer." >&2; exit 1; fi

echo "==> Installing system packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -qy git curl ca-certificates xz-utils python3-venv caddy unattended-upgrades >/dev/null
if [ "${TRABOT_SEARXNG:-yes}" = yes ] && ! command -v docker >/dev/null; then
  apt-get install -qy docker.io >/dev/null
fi

if [ ! -f /swapfile ] && [ "$(swapon --noheadings | wc -l)" = 0 ]; then
  echo "==> Adding 2 GB of swap so builds cannot run out of memory"
  { fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap -q /swapfile && swapon /swapfile \
      && echo '/swapfile none swap sw 0 0' >> /etc/fstab; } || { rm -f /swapfile; echo "Swap not added; continuing."; }
fi

echo "==> Creating users and folders"
id trabot >/dev/null 2>&1 || useradd --system --home-dir /var/lib/trabot --shell /usr/sbin/nologin trabot
id trabot-build >/dev/null 2>&1 || useradd --system --home-dir /var/cache/trabot-build --shell /usr/sbin/nologin trabot-build
install -d -o trabot-build -g trabot-build -m755 /opt/trabot /var/cache/trabot-build
install -d -o trabot -g trabot -m750 /var/lib/trabot
install -d -o trabot -g trabot -m700 /var/backups/trabot
install -d -m755 /etc/trabot

echo "==> Getting Node.js $NODE_MAJOR"
if [[ "$(/opt/node/bin/node --version 2>/dev/null || true)" != "v$NODE_MAJOR."* ]]; then
  case "$(uname -m)" in aarch64) arch=arm64 ;; x86_64) arch=x64 ;; *) echo "Unsupported CPU" >&2; exit 1 ;; esac
  tmp=$(mktemp -d)
  base="https://nodejs.org/dist/latest-v$NODE_MAJOR.x"
  curl -fsSL "$base/SHASUMS256.txt" -o "$tmp/sums"
  file=$(awk '{print $2}' "$tmp/sums" | grep -E "^node-v[0-9.]+-linux-$arch\.tar\.xz$")
  curl -fsSL "$base/$file" -o "$tmp/$file"
  ( cd "$tmp" && grep " $file\$" sums | sha256sum -c --quiet - )
  rm -rf /opt/node && install -d /opt/node
  tar -xJf "$tmp/$file" -C /opt/node --strip-components=1 --no-same-owner
  rm -rf "$tmp"
fi

echo "==> Getting Trabot ($BRANCH)"
build_git() { runuser -u trabot-build -- env HOME=/var/cache/trabot-build git "$@"; }
if [ -d /opt/trabot/.git ]; then
  build_git -C /opt/trabot fetch -q origin "$BRANCH"
else
  build_git clone -q --branch "$BRANCH" "$REPO" /opt/trabot
  build_git -C /opt/trabot fetch -q origin "$BRANCH"
fi
build_git -C /opt/trabot checkout -q -B "$BRANCH" FETCH_HEAD

. /opt/trabot/deploy/oracle/lib/common.sh
echo "$BRANCH" > /etc/trabot/branch

if [ ! -f "$ENV_FILE" ]; then
  say "Creating settings in $ENV_FILE"
  install -m640 -g trabot "$APP/backend/.env.example" "$ENV_FILE"
  set_env "$ENV_FILE" STARTING_CAPITAL 50000
fi
[ -f "$OPS_FILE" ] || printf 'HEALTHCHECK_URL=\nBACKUP_UPLOAD_URL=\n' | install -m600 /dev/stdin "$OPS_FILE"

build_app
install_system_files

if [ "${TRABOT_SEARXNG:-yes}" = yes ]; then
  say "Starting private search for research"
  install -d -m755 /etc/trabot/searxng
  [ -f /etc/trabot/searxng/settings.yml ] || \
    sed "s/@SECRET@/$(python3 -c 'import secrets;print(secrets.token_hex(32))')/" \
      "$APP/deploy/oracle/searxng-settings.yml" > /etc/trabot/searxng/settings.yml
  docker pull -q docker.io/searxng/searxng:latest >/dev/null
  systemctl enable -q --now trabot-searxng.service
fi

say "Starting Trabot"
systemctl enable -q trabot.service caddy.service
systemctl restart trabot.service caddy.service
wait_healthy || { journalctl -u trabot -n 30 --no-pager; die "Trabot did not start. The log is above."; }
systemctl start trabot-backup.service || echo "The first backup failed; see: journalctl -u trabot-backup"
systemctl enable -q --now trabot-backup.timer trabot-health.timer trabot-deploy.timer

if [ "${TRABOT_TAILSCALE:-yes}" = yes ]; then
  command -v tailscale >/dev/null || { say "Installing Tailscale"; curl -fsSL https://tailscale.com/install.sh | sh; }
  /usr/local/sbin/trabot connect
else
  say "Skipped Tailscale. The dashboard is only reachable on this server."
fi
