#!/bin/bash
# Started from the desktop's autostart. Shows the dashboard once the keyboard
# and mouse have been idle for IDLE_SECONDS. kiosk.sh closes it again on the
# next input.
IDLE_SECONDS="${MEDIAPI_IDLE_SECONDS:-120}"
DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=/dev/null
. "$DIR/wayland-env.sh"
command -v swayidle >/dev/null || { echo "swayidle is not installed" >&2; exit 1; }
exec swayidle -w timeout "$IDLE_SECONDS" "$DIR/kiosk.sh start"
