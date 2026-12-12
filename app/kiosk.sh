#!/bin/bash
# Open or close the full-screen MediaPi dashboard window.
#   kiosk.sh start | stop | restart
DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
. "$DIR/wayland-env.sh"
URL="http://127.0.0.1:8686/"
PROFILE="$HOME/.cache/mediapi-kiosk"
APP_ID="mediapi-kiosk"

running() { pgrep -f -- "--user-data-dir=$PROFILE" >/dev/null; }

# Chromium only hides the cursor (the page asks for that) after the pointer
# moves over it. The window opens under a still pointer, so the arrow would
# stay on screen. Once the page has loaded (it sets its title to "MediaPi"),
# nudge the pointer 1 pixel and back.
hide_cursor() {
  command -v wlrctl >/dev/null || return 0
  for _ in $(seq 60); do                 # wait up to 30 s for the page
    running || return 0
    timeout 2 wlrctl toplevel list 2>/dev/null | grep -q "^$APP_ID: MediaPi" && break
    sleep 0.5
  done
  sleep 0.3
  timeout 2 wlrctl pointer move 1 0
  timeout 2 wlrctl pointer move -1 0
}

# Close the dashboard on the next key press or mouse movement. This watcher
# counts as idle after 1 second without input; its resume runs on the next one.
close_on_input() {
  sleep 1
  running || return 0
  exec -a mediapi-closer swayidle timeout 1 true resume "$DIR/kiosk.sh stop"
}

case "${1:-}" in
  start)
    running && exit 0
    BIN="$(command -v chromium || command -v chromium-browser)" || {
      echo "Chromium is not installed" >&2
      exit 1
    }
    setsid "$BIN" --kiosk --incognito --noerrdialogs --disable-infobars \
      --no-first-run --password-store=basic --check-for-update-interval=31536000 \
      --disable-features=Translate --ozone-platform=wayland --class="$APP_ID" \
      --user-data-dir="$PROFILE" "$URL" >/dev/null 2>&1 </dev/null &
    (hide_cursor; close_on_input) >/dev/null 2>&1 </dev/null &
    ;;
  stop)
    pkill -f -- "^mediapi-closer " || true    # first, so idle.sh doesn't reopen it
    pkill -f -- "--user-data-dir=$PROFILE" || true
    ;;
  restart)
    "$0" stop
    sleep 1
    "$0" start
    ;;
  *)
    echo "usage: $0 start|stop|restart" >&2
    exit 2
    ;;
esac
