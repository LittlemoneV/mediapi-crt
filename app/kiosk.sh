#!/bin/bash
# Open or close the full-screen MediaPi dashboard window.
#   kiosk.sh start | stop | restart
DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
. "$DIR/wayland-env.sh"
URL="http://127.0.0.1:8686/"
PROFILE="$HOME/.cache/mediapi-kiosk"

case "${1:-}" in
  start)
    pgrep -f -- "--user-data-dir=$PROFILE" >/dev/null && exit 0
    BIN="$(command -v chromium || command -v chromium-browser)" || {
      echo "Chromium is not installed" >&2
      exit 1
    }
    setsid "$BIN" --kiosk --incognito --noerrdialogs --disable-infobars \
      --no-first-run --password-store=basic --check-for-update-interval=31536000 \
      --disable-features=Translate --ozone-platform=wayland \
      --user-data-dir="$PROFILE" "$URL" >/dev/null 2>&1 </dev/null &
    ;;
  stop)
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
