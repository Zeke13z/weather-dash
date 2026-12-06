#!/bin/bash
# Moves a command-line weather-dash setup (weather-dash-src/.env + ./update.sh) to an Unraid
# template, so the Docker page can manage it. Run on the Unraid server:
#   bash /mnt/user/appdata/weather-dash-src/unraid/install-template.sh
# It writes /boot/config/plugins/dockerMan/templates-user/my-weather-dash.xml with the token,
# port, time zone, cities and airports from .env (the token is never printed), and copies the
# other .env options to the data folder as /data/.env. It doesn't touch the container: after it,
# stop and remove (or rename) the old container, then Docker > Add Container > weather-dash > Apply.
set -euo pipefail

SRC="${SRC:-/mnt/user/appdata/weather-dash-src}"
DATA="${DATA:-/mnt/user/appdata/weather-dash}"
TEMPLATE="${TEMPLATE:-$SRC/unraid/weather-dash.xml}"
OUT="/boot/config/plugins/dockerMan/templates-user/my-weather-dash.xml"
ENVF="$SRC/.env"

[ -f "$ENVF" ] || { echo "No $ENVF found"; exit 1; }
[ -f "$TEMPLATE" ] || { echo "No template at $TEMPLATE"; exit 1; }

val() { { grep -E "^$1=" "$ENVF" || true; } | tail -1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"; }
# XML-escape a value and make it safe as a sed replacement.
esc() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g' -e 's/"/\&quot;/g' -e 's/[\\|&]/\\&/g'; }

TOKEN="$(val TEMPEST_TOKEN)"
[ -n "$TOKEN" ] || { echo "TEMPEST_TOKEN isn't set in $ENVF"; exit 1; }
PORT="$(val PORT)"; PORT="${PORT:-8080}"
TZV="$(val TZ)"; CITIES="$(val CITIES)"; AIRPORTS="$(val AIRPORTS)"

tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT
cp "$TEMPLATE" "$tmp"
sed -i -e "/Target=\"TEMPEST_TOKEN\"/ s|/>\$|>$(esc "$TOKEN")</Config>|" \
       -e "/Target=\"PORT\"/ s|>[^<]*</Config>|>$(esc "$PORT")</Config>|" \
       -e "s|\[PORT:[0-9]*\]|[PORT:$PORT]|" "$tmp"
[ -n "$TZV" ] && sed -i "/Target=\"TZ\"/ s|>[^<]*</Config>|>$(esc "$TZV")</Config>|" "$tmp"
[ -n "$CITIES" ] && sed -i "/Target=\"CITIES\"/ s|>[^<]*</Config>|>$(esc "$CITIES")</Config>|" "$tmp"
[ -n "$AIRPORTS" ] && sed -i "/Target=\"AIRPORTS\"/ s|>[^<]*</Config>|>$(esc "$AIRPORTS")</Config>|" "$tmp"
grep -qE 'Target="TEMPEST_TOKEN"[^>]*/>|Target="TEMPEST_TOKEN".*></Config>' "$tmp" && { echo "Token wasn't filled in"; exit 1; }

mkdir -p "$(dirname "$OUT")" "$DATA"
cp "$tmp" "$OUT"
chmod 600 "$OUT"
# Everything else from .env (except what the template now holds) goes to /data/.env.
grep -vE '^(TEMPEST_TOKEN|PORT|TZ|CITIES|AIRPORTS)=' "$ENVF" > "$DATA/.env"
chmod 600 "$DATA/.env"

echo "Template written: $OUT (port $PORT, token filled in)"
echo "Extra options:    $DATA/.env"
