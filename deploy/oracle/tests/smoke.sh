#!/usr/bin/env bash
# Checks an installed server. For throwaway machines only: it kills and restores the backend.
set -euo pipefail
url=http://127.0.0.1:8088
code() { curl -s -o /dev/null -m 10 -w '%{http_code}' "$@" || true; }
expect() {
  if [ "$2" = "$3" ]; then echo "ok: $1"; else echo "FAILED: $1 (wanted $2, got $3)"; exit 1; fi
}
# With the login merged, private routes answer 401 here. Either way the backend replied.
answered() { case "$1" in 200|401) echo yes ;; *) echo "no ($1)" ;; esac; }
wait_up() { for _ in $(seq 30); do [ "$(answered "$(code $url/api/status)")" = yes ] && return; sleep 1; done; return 1; }

expect "dashboard page" 200 "$(code $url/)"
expect "browsers check for a newer page" "no-cache" \
  "$(curl -s -D - -o /dev/null -m 10 $url/ | tr -d '\r' | sed -n 's/^[Cc]ache-[Cc]ontrol: //p')"
expect "API" yes "$(answered "$(code $url/api/status)")"
expect "other websites are refused" 403 "$(code -X POST -H 'Sec-Fetch-Site: cross-site' $url/api/kill-switch)"
expect "own dashboard is allowed" yes "$(answered "$(code -X POST -H 'Sec-Fetch-Site: same-origin' $url/api/kill-switch)")"
# The login compares these two, so Caddy must pass the original address through.
expect "the dashboard's address is passed through" yes "$(answered "$(code -X POST \
  -H 'Host: trabot.example.ts.net' -H 'Origin: https://trabot.example.ts.net' $url/api/kill-switch)")"
expect "nothing listens publicly" "" "$(sudo ss -Hltn | awk '{print $4}' | grep -E ':(8000|8080|8088)$' | grep -v '^127\.0\.0\.1:' || true)"

for _ in $(seq 60); do [ "$(code 'http://127.0.0.1:8080/search?q=nifty&format=json')" = 200 ] && break; sleep 2; done
expect "research search" 200 "$(code 'http://127.0.0.1:8080/search?q=nifty&format=json')"

sudo systemctl kill -s KILL trabot.service; sleep 7; wait_up
expect "restarts after a crash" active "$(systemctl is-active trabot)"

sudo touch /var/lib/trabot/upstox-session.json /var/lib/trabot/auth.sqlite3.test
sudo trabot backup
sudo rm /var/lib/trabot/upstox-session.json /var/lib/trabot/auth.sqlite3.test
latest=$(sudo sh -c 'ls -t /var/backups/trabot/trabot-*.tar.gz | head -1')
names=$(sudo tar -tzf "$latest" | grep -v '\.db$' || true)
expect "backups hold only databases, no login or broker secrets" "" "$names"
echo yes | sudo trabot restore "$latest"
expect "audit history is intact after a restore" true \
  "$(cd /opt/trabot/backend && sudo -u trabot env AUDIT_DB_PATH=/var/lib/trabot/audit.db PYTHONDONTWRITEBYTECODE=1 \
     /opt/trabot/venv/bin/python -c 'from app.audit import verify_chain; print(str(verify_chain()["valid"]).lower())')"

expect "real orders are off by default" "Paper only." "$(sudo trabot live)"
expect "the backend was told so" "LIVE_TRADING_ENABLED=false" \
  "$(sudo cat "/proc/$(systemctl show -p MainPID --value trabot)/environ" | tr '\0' '\n' | grep '^LIVE_TRADING_ENABLED')"

alerts=$(sudo python3 -I -c 'import sys; sys.path.insert(0, "/usr/local/lib/trabot"); import healthcheck; print(healthcheck.check_trades() or "none")')
expect "trade alerts can be read on the server" none "$alerts"
sudo trabot status | tee /tmp/status
grep -q '^OK\.' /tmp/status
