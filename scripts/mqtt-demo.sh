#!/usr/bin/env bash
# The whole MQTT path on one machine, without Docker:
#   Mosquitto (MQTT :1883, WebSockets :9001) → API with its MQTT bridge (:8000)
#   → web app (:3000, open /live) ← simulated Clips publishing rides.
#
#   scripts/mqtt-demo.sh                 # 6 riders x 2 days, one ride every 1.5 s
#   RIDERS=20 DAYS=3 PACE=0.5 scripts/mqtt-demo.sh
#
# Needs: mosquitto (brew install mosquitto), uv, node. Ctrl-C stops everything.
set -euo pipefail
cd "$(dirname "$0")/.."

RIDERS="${RIDERS:-6}"
DAYS="${DAYS:-2}"
PACE="${PACE:-1.5}"
LOGS="${TMPDIR:-/tmp}/umi-mqtt-demo"
mkdir -p "$LOGS"

command -v mosquitto >/dev/null || { echo "mosquitto is missing: brew install mosquitto (Linux: apt install mosquitto)"; exit 1; }
for port in 1883 9001 8000 3000; do
  if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "Port $port is already in use. Stop what runs there first (lsof -nP -iTCP:$port)."; exit 1
  fi
done

pids=()
cleanup() { echo; echo "Stopping…"; kill "${pids[@]}" 2>/dev/null || true; wait 2>/dev/null || true; }
trap cleanup EXIT INT TERM

wait_for() { # url, name
  for _ in $(seq 1 120); do curl -fs -o /dev/null "$1" && return 0; sleep 1; done
  echo "$2 did not start: see $LOGS"; exit 1
}

echo "1/4 MQTT broker (Mosquitto)       mqtt://127.0.0.1:1883 · ws://127.0.0.1:9001"
mosquitto -c infra/mosquitto/local.conf >"$LOGS/mosquitto.log" 2>&1 & pids+=($!)
sleep 1

echo "2/4 Database: migrate and seed the demo (SQLite)"
uv run --package umi-api umi-api migrate >"$LOGS/seed.log" 2>&1
uv run --package umi-api umi-api seed >>"$LOGS/seed.log" 2>&1

echo "3/4 API with its MQTT bridge      http://127.0.0.1:8000/docs"
UMI_MQTT_URL=mqtt://127.0.0.1:1883 uv run --package umi-api umi-api serve >"$LOGS/api.log" 2>&1 & pids+=($!)
wait_for http://127.0.0.1:8000/healthz "The API"

echo "    Web app                       http://localhost:3000/live"
NEXT_PUBLIC_API_URL=http://127.0.0.1:8000 NEXT_PUBLIC_MQTT_WS_URL=ws://127.0.0.1:9001 npx next dev -p 3000 >"$LOGS/web.log" 2>&1 & pids+=($!)
wait_for http://localhost:3000/live "The web app"

echo
echo "  → Open http://localhost:3000/live now, then press Enter to start the Clips."
echo "    (Raw messages in another terminal: mosquitto_sub -h 127.0.0.1 -v -t 'umi/v1/clips/+/receipts' -t 'umi/v1/live/rides')"
read -r _

echo "4/4 $RIDERS simulated riders x $DAYS days publish their rides over MQTT"
uv run --package umi-sim umi-sim fleet --riders "$RIDERS" --days "$DAYS" --seed 7 \
  --api http://127.0.0.1:8000 --mqtt mqtt://127.0.0.1:1883 --pace "$PACE" --concurrency 1

echo
echo "Done. The page stays live: run the simulator again in another terminal, e.g."
echo "  uv run --package umi-sim umi-sim fleet --riders 10 --days 1 --seed 3 --api http://127.0.0.1:8000 --mqtt mqtt://127.0.0.1:1883 --pace 1"
echo "Ctrl-C to stop the broker, the API and the web app. Logs: $LOGS"
wait
