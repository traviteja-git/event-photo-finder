#!/usr/bin/env bash
# One command for daily use:  ./photos.sh start | stop | status | logs
set -euo pipefail
cd "$(dirname "$0")"
PID=data/caffeinate.pid

get() { sed -n "s/^$1=//p" .env 2>/dev/null | tail -1 | sed "s/^'//; s/'$//; s/\\\\'/'/g"; }

awake_stop() {
  if [[ -f $PID ]] && ps -p "$(cat $PID)" -o command= 2>/dev/null | grep -q caffeinate; then
    kill "$(cat $PID)"
  fi
  rm -f $PID
}

link() {
  case "$(get COMPOSE_PROFILES)" in
    quick)  docker compose logs quicktunnel 2>&1 | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' | tail -1 ;;
    tunnel) get PUBLIC_URL ;;
    *)      echo "http://localhost:8080 (this computer only)" ;;
  esac
}

case "${1:-}" in
  start)
    ./setup.sh
    if command -v caffeinate >/dev/null; then   # macOS: do not sleep while guests are using it
      awake_stop
      nohup caffeinate -ims >/dev/null 2>&1 &
      echo $! > $PID
      echo "Your Mac will stay awake until you run: ./photos.sh stop (keep it plugged in)."
    fi ;;
  stop)
    awake_stop
    docker compose down
    echo "Stopped. Your settings and index are kept."
    [[ "$(get COMPOSE_PROFILES)" != quick ]] || echo "The next start gives a new quick link." ;;
  status)
    ok()  { echo "  OK    $*"; }
    bad() { echo "  FAIL  $*"; FAILED=1; }
    FAILED=0
    docker info >/dev/null 2>&1 && ok "Docker is running" || { bad "Docker is not running"; exit 1; }
    [[ -d "$(get PHOTOS_PATH)" ]] && ok "Photo folder is visible" || bad "Cannot see the photo folder. Is the drive plugged in?"
    for service in database immich-server immich-machine-learning finder admin indexer; do
      docker compose ps --status running --services 2>/dev/null | grep -qx "$service" && ok "$service" || bad "$service is not running"
    done
    docker compose exec -T immich-server ls /photos >/dev/null 2>&1 && ok "Docker can read the drive" \
      || bad "Docker cannot read the drive. Restart Docker Desktop, then run: ./photos.sh start"
    curl -fsS -m 10 http://localhost:8080/api/info >/dev/null 2>&1 && ok "Guest page answers" || bad "Guest page does not answer"
    URL="$(link || true)"
    echo "  Guest link:  ${URL:-not found}"
    if [[ "$URL" == https://* ]]; then
      curl -fsS -m 20 "$URL/api/info" >/dev/null 2>&1 && ok "Public link answers" || bad "Public link does not answer from this computer"
    fi
    echo "  Indexing:    $(curl -fsS -m 30 http://localhost:8081/api/status 2>/dev/null \
      | sed -n 's/.*"IMAGE":{"done":\([0-9]*\),"total":\([0-9]*\)},"VIDEO":{"done":\([0-9]*\),"total":\([0-9]*\)}.*/photos \1 of \2, videos \3 of \4/p')"
    echo "  Your page:   http://localhost:8081"
    exit $FAILED ;;
  smooth)   # small viewing copies so videos play without buffering
    echo "Free space on this computer: $(df -h data/library | awk 'NR==2 {print $4}')"
    shift
    export DOCKER_CLI_HINTS=false   # "nothing to do" is not a Compose error
    if docker compose exec -e ADMIN_EMAIL="$(get ADMIN_EMAIL)" -e ADMIN_PASSWORD="$(get ADMIN_PASSWORD)" \
        admin python -m app.smooth "$@"; then
      grep -q '^VIDEO_COPIES=' .env || echo 'VIDEO_COPIES=720' >> .env
    fi ;;
  logs) docker compose logs --tail 50 -f finder indexer ;;
  *) echo "Usage: ./photos.sh start | stop | status | smooth | logs"; exit 1 ;;
esac
