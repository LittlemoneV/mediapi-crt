#!/bin/bash
# Started from the desktop's autostart. Shows the dashboard shortly after login
# and whenever the keyboard and mouse have been idle for IDLE_SECONDS.
# kiosk.sh closes it again on the next input.
IDLE_SECONDS="${MEDIAPI_IDLE_SECONDS:-120}"
STARTUP_SECONDS="${MEDIAPI_STARTUP_SECONDS:-10}"
DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
. "$DIR/wayland-env.sh"
command -v swayidle >/dev/null || { echo "swayidle is not installed" >&2; exit 1; }

# Open it soon after login, so a Pi with no mouse or keyboard doesn't sit on
# the desktop until the first idle timeout.
(sleep "$STARTUP_SECONDS"; "$DIR/kiosk.sh" start) &

# If Chromium quits or crashes while the dashboard should be up (the watcher
# that closes it on input is still waiting), open it again. Without this a
# headless Pi would stay on the desktop, since nothing ever ends the idle.
(while sleep 30; do
  if pgrep -f "^mediapi-closer " >/dev/null &&
     ! pgrep -f -- "--user-data-dir=$HOME/.cache/mediapi-kiosk" >/dev/null; then
    "$DIR/kiosk.sh" restart
  fi
done) &

exec swayidle -w timeout "$IDLE_SECONDS" "$DIR/kiosk.sh start"
