#!/bin/sh
# Pull the latest code, rebuild the image and restart the container.
# Run from this folder on the Unraid server:  ./update.sh
# Works without docker compose (stock Unraid doesn't have it).
# Settings come from .env next to this file (TEMPEST_TOKEN, PORT, ...).
# Write .env values without quotes: KEY=value
set -e
cd "$(dirname "$0")"
[ -f .env ] || { echo "No .env here. Run: cp .env.example .env  (then add your token)" >&2; exit 1; }
envval() { sed -n "s/^$1=//p" .env | tail -n 1 | sed 's/^"\(.*\)"$/\1/; s/^'"'"'\(.*\)'"'"'$/\1/'; }
DATA_DIR="${DATA_DIR:-$(envval DATA_DIR)}"
DATA_DIR="${DATA_DIR:-/mnt/user/appdata/weather-dash}"
mkdir -p "$DATA_DIR"
GIT_PAGER=cat git pull --ff-only
docker build -t weather-dash:local .
# Keep the old container until the new one has started.
docker rm -f weather-dash-old >/dev/null 2>&1 || true
docker rename weather-dash weather-dash-old >/dev/null 2>&1 && docker stop weather-dash-old >/dev/null || true
if docker run -d --name weather-dash --restart unless-stopped --network host \
    --env-file .env -e DB_PATH=/data/weather.db \
    -v "$DATA_DIR":/data weather-dash:local >/dev/null; then
  docker rm -f weather-dash-old >/dev/null 2>&1 || true
else
  echo "New container failed to start; bringing the old one back." >&2
  docker rm -f weather-dash >/dev/null 2>&1 || true
  docker rename weather-dash-old weather-dash >/dev/null 2>&1 && docker start weather-dash >/dev/null
  exit 1
fi
PORT="$(envval PORT)"
echo "weather-dash restarted on port ${PORT:-8080}. Logs: docker logs weather-dash --tail 50"
