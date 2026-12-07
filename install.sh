#!/bin/bash
# Install or update mediapi-crt: an AirPlay receiver plus a full-screen
# clock / weather / now-playing / visualizer dashboard for a CRT.
#
# Run from the repo folder as the desktop user, not root:
#     ./install.sh
# To update later:  git pull && ./install.sh   (your config.json is kept)
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP="$HOME/mediapi-display"
UNITS="$HOME/.config/systemd/user"
SPS_CONF="$HOME/.config/shairport-sync.conf"
LABWC_DIR="$HOME/.config/labwc"
AUTOSTART="$LABWC_DIR/autostart"
MARK="# MediaPi dashboard (shows when the desktop is idle)"

say() { printf '\n==> %s\n' "$*"; }

if [ "$(id -u)" -eq 0 ]; then
  echo "Run this as your normal desktop user, without sudo." >&2
  exit 1
fi

say "Installing packages"
pkgs=(shairport-sync cava swayidle)
if ! command -v chromium >/dev/null && ! command -v chromium-browser >/dev/null; then
  pkgs+=(chromium)
fi
sudo apt-get update -qq
sudo apt-get install -y "${pkgs[@]}"

say "Copying the dashboard to $APP"
mkdir -p "$APP"
cp -r "$REPO"/app/. "$APP"/
chmod +x "$APP/server.py" "$APP/kiosk.sh" "$APP/idle.sh"

if [ ! -f "$APP/config.json" ]; then
  say "Weather location"
  city="" region=""
  if [ -t 0 ]; then
    read -r -p "   City for the weather (leave blank to skip): " city
    if [ -n "$city" ]; then
      read -r -p "   State or region, to pick the right $city: " region
    fi
  fi
  python3 - "$REPO/config.example.json" "$APP/config.json" "$city" "$region" <<'PY'
import json, sys
src, dst, city, region = sys.argv[1:5]
with open(src) as f:
    cfg = json.load(f)
cfg["city"], cfg["region"] = city.strip(), region.strip()
with open(dst, "w") as f:
    json.dump(cfg, f, indent=2)
    f.write("\n")
PY
  echo "   Saved in $APP/config.json (edit it any time)"
fi

say "Setting up the AirPlay receiver for your desktop session"
# The packaged system service starts before the desktop's PipeWire audio
# exists and can't reach it, so shairport-sync runs as this user instead.
sudo systemctl disable --now shairport-sync.service >/dev/null 2>&1 || true
mkdir -p "$(dirname "$SPS_CONF")" "$UNITS"
if [ -f "$SPS_CONF" ] && ! cmp -s "$SPS_CONF" "$REPO/system/shairport-sync.conf"; then
  cp "$SPS_CONF" "$SPS_CONF.bak"
  echo "   Previous settings saved as $SPS_CONF.bak"
fi
cp "$REPO/system/shairport-sync.conf" "$SPS_CONF"
cp "$REPO/system/shairport-sync.service" "$REPO/system/mediapi-display.service" "$UNITS"/
rm -f "$HOME/.config/autostart/shairport-sync.desktop"   # left over from older setups

say "Starting AirPlay and the dashboard server"
systemctl --user daemon-reload
systemctl --user enable shairport-sync.service mediapi-display.service >/dev/null
systemctl --user stop shairport-sync.service 2>/dev/null || true
# Let PipeWire look for the HDMI output again, in case an older setup had
# shairport-sync holding the sound device when PipeWire started.
systemctl --user restart wireplumber.service 2>/dev/null || true
sleep 3
sink="$(wpctl inspect @DEFAULT_AUDIO_SINK@ 2>/dev/null | sed -n 's/.*node.name = "\(.*\)"/\1/p')"
if [ "$sink" = auto_null ] || [ -z "$sink" ]; then
  echo "   PipeWire has no real audio output right now (only its dummy output)."
  echo "   If it was switched off while something else held the device, reset"
  echo "   WirePlumber's saved choices and run ./install.sh again:"
  echo "     mv ~/.local/state/wireplumber ~/.local/state/wireplumber.old"
  echo "     systemctl --user restart wireplumber"
else
  # AirPlay always sends full level, so the Pi stays at 100% and the stereo
  # sets the loudness.
  wpctl set-volume @DEFAULT_AUDIO_SINK@ 1.0 2>/dev/null || true
  echo "   Audio output: $sink (volume 100%)"
fi
systemctl --user restart shairport-sync.service mediapi-display.service
sudo loginctl enable-linger "$USER"   # keep them running without a login

say "Adding the idle watcher to the desktop's autostart"
if grep -qs 'mediapi-display/idle.sh' "$AUTOSTART"; then
  echo "   Already there."
else
  # labwc either merges the system and user autostart files (-m) or runs
  # only the user one. In the second case the user file must also carry the
  # system lines, or the panel and desktop would stop starting.
  merge=unknown
  if args="$(pgrep -a -x labwc)"; then
    if grep -qE -- '(^| )(-m|--merge-config)( |$)' <<<"$args"; then merge=yes; else merge=no; fi
  elif grep -sqE -- '(-m|--merge-config)' /usr/bin/labwc-pi /usr/share/wayland-sessions/*.desktop; then
    merge=yes
  fi

  if [ "$merge" = unknown ] && [ ! -f "$AUTOSTART" ]; then
    echo "   Could not tell how this desktop loads autostart files."
    echo "   Log in to the desktop, then run ./install.sh again."
  else
    mkdir -p "$LABWC_DIR"
    if [ ! -f "$AUTOSTART" ] && [ "$merge" = no ] && [ -f /etc/xdg/labwc/autostart ]; then
      cp /etc/xdg/labwc/autostart "$AUTOSTART"
      echo "   Copied the system autostart first so the panel and desktop keep starting."
    fi
    printf '\n%s\n%s/idle.sh >/dev/null 2>&1 &\n' "$MARK" "$APP" >> "$AUTOSTART"
    echo "   Added to $AUTOSTART"
  fi
fi

say "Starting the idle watcher"
if pgrep -x labwc >/dev/null; then
  pkill -f "swayidle .*mediapi-display/kiosk.sh" 2>/dev/null || true
  setsid "$APP/idle.sh" >/dev/null 2>&1 </dev/null &
  echo "   Running now."
else
  echo "   The desktop isn't running; it will start at the next login."
fi

cat <<EOF

Done. On your iPhone or Mac, pick "$(hostname)" as the AirPlay speaker.
Leave the keyboard and mouse alone for 2 minutes and the dashboard fills
the screen; touch either one and the desktop comes back.

  See it right away:  $APP/kiosk.sh start    (close: $APP/kiosk.sh stop)
  Settings:           $APP/config.json, then
                      systemctl --user restart mediapi-display
  Idle delay:         IDLE_SECONDS in $APP/idle.sh (log out and back in after)
  Logs:               journalctl --user-unit mediapi-display --user-unit shairport-sync -f
EOF
