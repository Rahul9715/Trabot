# shellcheck shell=bash disable=SC2034
# Shared by install.sh and the trabot command.
APP=/opt/trabot
LIB=/usr/local/lib/trabot
ENV_FILE=/etc/trabot/trabot.env
OPS_FILE=/etc/trabot/ops.env
BUILD_USER=trabot-build

say() { printf '\n==> %s\n' "$*"; }
die() { printf 'Error: %s\n' "$*" >&2; exit 1; }
as_build() { runuser -u "$BUILD_USER" -- env HOME=/var/cache/trabot-build PATH="/opt/node/bin:$PATH" "$@"; }

# set_env FILE KEY VALUE: replace or add one setting, keeping permissions.
set_env() {
  KEY="$2" VALUE="$3" python3 -I - "$1" <<'PY'
import os, sys, pathlib
path, key, value = pathlib.Path(sys.argv[1]), os.environ["KEY"], os.environ["VALUE"]
if any(c in value for c in "\r\n\"'\\"):
    sys.exit("That value contains a quote, backslash or line break.")
lines = path.read_text().splitlines()
new = f"{key}={value}"
hits = [i for i, line in enumerate(lines) if line.split("=", 1)[0].strip() == key]
if hits:
    lines[hits[0]] = new
    lines = [l for i, l in enumerate(lines) if i not in hits[1:]]
else:
    lines.append(new)
path.write_text("\n".join(lines) + "\n")
PY
}

# Build the code that is checked out in $APP. The running service is not touched.
build_app() {
  say "Installing Python packages"
  [ -x "$APP/venv/bin/python" ] || as_build python3 -m venv "$APP/venv"
  as_build "$APP/venv/bin/pip" install -q --disable-pip-version-check -r "$APP/backend/requirements.txt"
  as_build "$APP/venv/bin/python" -m compileall -q "$APP/backend/app"
  say "Building the dashboard"
  ( cd "$APP/frontend" && as_build npm ci --no-audit --no-fund --loglevel=error \
      && VITE_API_BASE='' as_build npm run build -- --outDir dist.new --emptyOutDir )
  as_build rm -rf "$APP/frontend/dist.old"
  [ ! -d "$APP/frontend/dist" ] || as_build mv "$APP/frontend/dist" "$APP/frontend/dist.old"
  as_build mv "$APP/frontend/dist.new" "$APP/frontend/dist"
}

# Copy root-run files out of the checkout, so the build user cannot change what root runs.
install_system_files() {
  local src="$APP/deploy/oracle"
  install -d -m755 "$LIB"
  install -m644 "$src"/lib/* "$src/safety.env" "$LIB/"
  install -m755 "$src/trabot" /usr/local/sbin/trabot
  install -m644 "$src"/systemd/* /etc/systemd/system/
  install -m644 "$src/Caddyfile" /etc/caddy/Caddyfile
  systemctl daemon-reload
}

wait_healthy() {
  for _ in $(seq 1 30); do
    # Versions with a login answer on /api/health; older ones only on /api/status.
    curl -fsS -m 5 http://127.0.0.1:8088/api/health >/dev/null 2>&1 && return 0
    curl -fsS -m 5 http://127.0.0.1:8088/api/status >/dev/null 2>&1 && return 0
    sleep 2
  done
  return 1
}
