#!/usr/bin/env bash
# Plug in your drive, run this, share the link. Works on macOS, Linux and Windows (WSL2).
set -euo pipefail
cd "$(dirname "$0")"

die()  { echo "ERROR: $*" >&2; exit 1; }
rand() { LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c "$1" || true; }
get()  { sed -n "s/^$1=//p" .env | tail -1 | sed "s/^'//; s/'$//; s/\\\\'/'/g"; }
esc()  { printf '%s' "$1" | sed "s/'/\\\\'/g"; }   # for single-quoted .env values

command -v docker >/dev/null || die "Install Docker Desktop first: https://docs.docker.com/get-docker/"
docker info >/dev/null 2>&1   || die "Docker is installed but not running. Start it and try again."
docker compose version >/dev/null 2>&1 || die "Docker Compose v2 is required."

ask() { # ask VAR "Question" "default"
  local reply
  read -r -p "$2${3:+ [$3]}: " reply
  reply="${reply:-$3}"
  printf -v "$1" '%s' "$reply"
}

# Double-clicked on a Mac: choose the folder in a window instead of typing a path.
if [[ ! -f .env && "${GUI:-}" == 1 ]] && command -v osascript >/dev/null; then
  PICKED="$(osascript -e 'POSIX path of (choose folder with prompt "Choose the folder with your photos and videos")')" \
    || die "No folder chosen."
  MODE_PICKED="$(osascript -e 'button returned of (display dialog "Who should be able to open the gallery?" buttons {"Only this Mac", "Anyone with the link"} default button "Only this Mac")')"
fi

if [[ ! -f .env ]]; then
  echo "Let's set up your gallery."
  if [[ -n "${PICKED:-}" ]]; then PHOTOS="$PICKED"; else
    ask PHOTOS "Folder with your photos and videos (you can drag it here)" ""
  fi
  PHOTOS="${PHOTOS//\\/}"; PHOTOS="${PHOTOS%/}"   # drag-and-drop adds backslashes
  [[ -d "$PHOTOS" ]] || die "Folder not found: $PHOTOS"
  if [[ -n "${PICKED:-}" ]]; then
    # Name, passcode and folders can be changed later at http://localhost:8081
    NAME="Our Event"; PASS="$(rand 10)"; MODE=local
    [[ "${MODE_PICKED:-}" == "Anyone with the link" ]] && MODE=quick
  else
    ask NAME "Gallery name" "Our Event"
    ask PASS "Guest passcode (8+ characters)" "$(rand 10)"
    (( ${#PASS} >= 8 )) || die "Passcode must be at least 8 characters."
    echo "How should guests reach it?"
    echo "  local  - only this computer (try it first)"
    echo "  quick  - temporary public link, no domain needed"
    echo "  tunnel - permanent link on your own domain (docs/CLOUDFLARE.md)"
    ask MODE "Choose" "local"
    [[ "$MODE" =~ ^(local|quick|tunnel)$ ]] || die "Choose local, quick or tunnel."
  fi
  TOKEN=""; URL=""
  if [[ "$MODE" == tunnel ]]; then
    ask TOKEN "Cloudflare tunnel token" ""
    ask URL "Public address, e.g. https://photos.example.com" ""
  fi
  ( umask 077
    cat > .env <<ENV
PHOTOS_PATH='$(esc "$PHOTOS")'
GALLERY_NAME='$(esc "$NAME")'
GUEST_PASSCODE='$(esc "$PASS")'
SHARED_ALBUMS=''
MATCH_THRESHOLD=0.5
COMPOSE_PROFILES=$MODE
TUNNEL_TOKEN='$TOKEN'
PUBLIC_URL='$URL'
ADMIN_EMAIL='admin@example.com'
ADMIN_PASSWORD='$(rand 20)'
DB_PASSWORD='$(rand 32)'
FINDER_DB_PASSWORD='$(rand 32)'
IMMICH_VERSION=v4.0.1
FACE_ENGINE=immich
ENV
  )
  echo "Saved settings to .env"
else
  echo "Using existing .env (delete it to be asked again)."
fi

[[ -d "$(get PHOTOS_PATH)" ]] || die "Cannot see $(get PHOTOS_PATH). Is the drive plugged in?"
mkdir -p data/library
[[ -f event-map.txt ]] || cp event-map.example.txt event-map.txt

docker compose up -d --build --remove-orphans
docker compose restart finder admin indexer   # re-read .env and event-map.txt
# Scanning while Docker has lost the drive would hide every photo from the gallery.
docker compose exec -T immich-server ls /photos >/dev/null 2>&1 \
  || die "Docker cannot read your drive. Quit Docker Desktop, check the drive opens in Finder, open Docker and try again."
docker compose run --rm --no-deps \
  -e ADMIN_EMAIL="$(get ADMIN_EMAIL)" -e ADMIN_PASSWORD="$(get ADMIN_PASSWORD)" \
  -e DB_PASSWORD="$(get DB_PASSWORD)" \
  finder python -m app.bootstrap

case "$(get COMPOSE_PROFILES)" in
  quick)
    URL=""
    for _ in $(seq 1 30); do
      URL="$(docker compose logs quicktunnel 2>&1 | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' | tail -1 || true)"
      [[ -n "$URL" ]] && break
      sleep 2
    done ;;
  tunnel) URL="$(get PUBLIC_URL)" ;;
  *)      URL="http://localhost:8080" ;;
esac

PASSCODE_NOW="$(docker compose exec -T finder python -c \
  'import os; from app import store; print(store.settings().get("passcode") or os.environ["GUEST_PASSCODE"])')"

cat <<DONE

Ready.
  Guest link:     ${URL:-not ready yet, run: docker compose logs quicktunnel}
  Passcode:       $PASSCODE_NOW
  Your page:      http://localhost:8081  (settings, folders, progress, activity)
  Immich:         http://localhost:2283  (login is in .env)

Face detection runs in the background. Watch it in the admin UI under
Administration > Job Queues. Share the link once the queues are empty.
DONE
