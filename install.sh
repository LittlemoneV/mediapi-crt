#!/bin/bash
# Install or update mediapi-crt: an AirPlay receiver plus a full-screen
# clock / weather / now-playing / visualizer dashboard for a CRT.
#
# Run from the repo folder as the desktop user, not root:
#     ./install.sh
# To update later:  git pull && ./install.sh   (your config.json is kept)
# To change the weather city, units or clock:  ./install.sh --reconfigure
set -euo pipefail

RECONFIGURE=0
for arg in "$@"; do
  case "$arg" in
    --reconfigure) RECONFIGURE=1 ;;
    -h|--help) sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $arg (try --help)" >&2; exit 2 ;;
  esac
done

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

codename="$( (. /etc/os-release && echo "${VERSION_CODENAME:-}") 2>/dev/null || true)"
if [ "$codename" != trixie ]; then
  echo "Note: this was built for Raspberry Pi OS Trixie, and this system is" >&2
  echo "      '${codename:-unknown}'. Continuing, but some steps may not work." >&2
fi

# Best guess at the country: from the time zone, then the locale.
guess_country() {
  local tz="" cc="" lang
  tz="$(timedatectl show -p Timezone --value 2>/dev/null || true)"
  if [ -z "$tz" ]; then
    tz="$(readlink -f /etc/localtime 2>/dev/null || true)"
    tz="${tz#*/zoneinfo/}"
  fi
  if [ -n "$tz" ] && [ -r /usr/share/zoneinfo/zone.tab ]; then
    cc="$(awk -v tz="$tz" '$3 == tz { print $1; exit }' /usr/share/zoneinfo/zone.tab || true)"
  fi
  if [ -z "$cc" ]; then
    lang="${LC_ALL:-${LC_MEASUREMENT:-${LANG:-}}}"
    if [[ "$lang" =~ ^[a-z]+_([A-Z]{2}) ]]; then cc="${BASH_REMATCH[1]}"; fi
  fi
  echo "${cc:-US}"
}

# ask VAR "question" default    (Enter keeps the default)
ask() {
  local _ans=""
  read -r -p "   $2 [$3]: " _ans || true
  printf -v "$1" '%s' "${_ans:-$3}"
}

say "Installing packages"
pkgs=(shairport-sync cava swayidle wlrctl espeak-ng curl)
if ! command -v chromium >/dev/null && ! command -v chromium-browser >/dev/null; then
  pkgs+=(chromium)
fi
sudo apt-get update -qq
sudo apt-get install -y "${pkgs[@]}"

say "Copying the dashboard to $APP"
mkdir -p "$APP"
cp -r "$REPO"/app/. "$APP"/
chmod +x "$APP/server.py" "$APP/kiosk.sh" "$APP/idle.sh" "$APP/alert-test.sh"

if [ ! -f "$APP/config.json" ] || [ "$RECONFIGURE" = 1 ]; then
  say "Weather and clock"
  city="" region="" cc="$(guess_country)"
  case "$cc" in US|LR|BS|BZ|KY|PW|FM|MH) unit=F ;; *) unit=C ;; esac
  case "$cc" in US|CA|AU|NZ|IN|PH|PK|BD|EG|SA) clock=12 ;; *) clock=24 ;; esac
  if [ -f "$APP/config.json" ]; then       # --reconfigure: offer the current settings
    mapfile -t cur < <(python3 -c '
import json, sys
c = json.load(open(sys.argv[1]))
print(c.get("city") or "")
print(c.get("region") or "")
print((c.get("country_code") or "").upper())
print("C" if c.get("temperature_unit") == "celsius" else "F")
print("24" if c.get("clock_24h") else "12")' "$APP/config.json")
    city="${cur[0]:-}" region="${cur[1]:-}" cc="${cur[2]:-$cc}" unit="${cur[3]:-$unit}" clock="${cur[4]:-$clock}"
  fi

  if [ -t 0 ]; then
    reply=""
    if [ -n "$city" ]; then
      read -r -p "   City for the weather [$city] (type none to turn weather off): " reply || true
      old_city="$city"
      case "${reply,,}" in "") ;; none) city="" ;; *) city="$reply" ;; esac
      [ "$city" = "$old_city" ] || region=""
    else
      read -r -p "   City for the weather (leave blank to skip): " reply || true
      city="$reply"
    fi
    if [ -n "$city" ]; then
      if [ -n "$region" ]; then
        ask region "State or region, to pick the right $city" "$region"
      else
        read -r -p "   State or region, to pick the right $city (optional): " region || true
      fi
      while :; do
        ask reply "Country code" "$cc"
        if [[ "$reply" =~ ^[A-Za-z]{2}$ ]]; then cc="${reply^^}"; break; fi
        echo "   Two letters, like US, CA or GB."
      done
      while :; do
        ask reply "Temperature in Fahrenheit or Celsius (F/C)" "$unit"
        case "${reply,,}" in
          f|fahrenheit) unit=F; break ;;
          c|celsius) unit=C; break ;;
          *) echo "   Type F or C." ;;
        esac
      done
    fi
    while :; do
      ask reply "12 or 24-hour clock (12/24)" "$clock"
      case "$reply" in 12|24) clock="$reply"; break ;; *) echo "   Type 12 or 24." ;; esac
    done
  fi

  python3 - "$REPO/config.example.json" "$APP/config.json" "$city" "$region" "$cc" "$unit" "$clock" <<'PY'
import json, os, sys
example, path, city, region, cc, unit, clock = sys.argv[1:8]
fresh = not os.path.exists(path)
with open(example if fresh else path) as f:
    cfg = json.load(f)
city, region = city.strip(), region.strip()
if city != (cfg.get("city") or ""):
    cfg["latitude"] = cfg["longitude"] = None      # a new city replaces fixed coordinates
temp = "celsius" if unit == "C" else "fahrenheit"
if fresh or cfg.get("temperature_unit") != temp:
    cfg["wind_speed_unit"] = "mph" if unit == "F" or cc in ("GB", "LR") else "kmh"
cfg.update(city=city, region=region, country_code=cc, temperature_unit=temp, clock_24h=clock == "24")
with open(path, "w") as f:
    json.dump(cfg, f, indent=2)
    f.write("\n")
PY
  echo "   Saved in $APP/config.json (edit it any time, or run ./install.sh --reconfigure)"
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
sudo loginctl enable-linger "${USER:-$(id -un)}"   # keep them running without a login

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
  pkill -f "mediapi-display/idle.sh" 2>/dev/null || true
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
  City, units, clock: ./install.sh --reconfigure
  Test weather alert: $APP/alert-test.sh warning   (or advisory, clear)
  Other settings:     $APP/config.json, then
                      systemctl --user restart mediapi-display
  Idle delay:         IDLE_SECONDS in $APP/idle.sh (log out and back in after);
                      the dashboard also opens 10 s after login
  Logs:               journalctl --user-unit mediapi-display --user-unit shairport-sync -f
EOF
