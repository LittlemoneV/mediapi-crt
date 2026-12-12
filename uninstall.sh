#!/bin/bash
# Remove the mediapi-crt dashboard. AirPlay (shairport-sync) keeps working.
#     ./uninstall.sh         remove the dashboard, keep config.json
#     ./uninstall.sh --all   remove config.json too
set -euo pipefail

APP="$HOME/mediapi-display"
AUTOSTART="$HOME/.config/labwc/autostart"

if [ -x "$APP/kiosk.sh" ]; then
  "$APP/kiosk.sh" stop || true
fi
pkill -f "swayidle .*mediapi-display/kiosk.sh" 2>/dev/null || true
pkill -f "mediapi-display/idle.sh" 2>/dev/null || true

systemctl --user disable --now mediapi-display.service 2>/dev/null || true
rm -f "$HOME/.config/systemd/user/mediapi-display.service"
systemctl --user daemon-reload

if [ -f "$AUTOSTART" ]; then
  sed -i '/^# MediaPi dashboard/d; /mediapi-display\/idle\.sh/d' "$AUTOSTART"
fi

if [ "${1:-}" = "--all" ]; then
  rm -rf "$APP"
elif [ -d "$APP" ]; then
  find "$APP" -mindepth 1 ! -name config.json -exec rm -rf {} +
fi
rm -rf "$HOME/.cache/mediapi-kiosk"

echo "Dashboard removed. AirPlay still works."
echo "To turn AirPlay off as well:  systemctl --user disable --now shairport-sync"
