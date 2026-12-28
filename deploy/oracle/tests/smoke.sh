#!/usr/bin/env bash
# Checks an installed server. For throwaway machines only: it kills and restores the backend.
set -euo pipefail
url=http://127.0.0.1:8088
code() { curl -s -o /dev/null -m 10 -w '%{http_code}' "$@" || true; }
expect() { [ "$2" = "$3" ] && echo "ok: $1" || { echo "FAILED: $1 (wanted $2, got $3)"; exit 1; }; }
wait_up() { for _ in $(seq 30); do [ "$(code $url/api/status)" = 200 ] && return; sleep 1; done; return 1; }

expect "dashboard page" 200 "$(code $url/)"
expect "API" 200 "$(code $url/api/status)"
expect "other websites are refused" 403 "$(code -X POST -H 'Sec-Fetch-Site: cross-site' $url/api/kill-switch)"
expect "own dashboard is allowed" 200 "$(code -X POST -H 'Sec-Fetch-Site: same-origin' $url/api/kill-switch)"
expect "nothing listens publicly" "" "$(sudo ss -Hltn | awk '{print $4}' | grep -E ':(8000|8080|8088)$' | grep -v '^127\.0\.0\.1:' || true)"

for _ in $(seq 60); do [ "$(code 'http://127.0.0.1:8080/search?q=nifty&format=json')" = 200 ] && break; sleep 2; done
expect "research search" 200 "$(code 'http://127.0.0.1:8080/search?q=nifty&format=json')"

sudo systemctl kill -s KILL trabot.service; sleep 7; wait_up
expect "restarts after a crash" active "$(systemctl is-active trabot)"

sudo trabot backup
latest=$(sudo sh -c 'ls -t /var/backups/trabot/trabot-*.tar.gz | head -1')
echo yes | sudo trabot restore "$latest"
expect "audit history is intact after a restore" true "$(curl -s $url/api/audit/verify | python3 -c 'import json,sys; print(str(json.load(sys.stdin)["valid"]).lower())')"

sudo trabot status | tee /tmp/status
grep -q '^OK\.' /tmp/status
