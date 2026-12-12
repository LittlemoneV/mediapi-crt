# mediapi-crt

Clock, weather, AirPlay now-playing and a music visualizer for a Raspberry Pi
hooked up to a CRT TV and a stereo.

![The dashboard at 640x480: idle clock, now playing, a long title scrolling, paused](docs/preview.png)

The Pi works as an AirPlay speaker. When the desktop sits idle, the TV switches
to a full-screen dashboard styled like the fluorescent display on a late-80s,
early-90s rack stereo:

- **Idle:** a big seven-segment clock, the date and the current weather, with
  weather icons that light up in combinations (cloud and rain, sun and cloud)
  and a 7-band spectrum along the bottom. Legends across the top light up for
  AIRPLAY, STEREO (sound is playing), DEMO (a slow wave when nothing plays) and
  DIMMER (overnight).
- **While music plays:** the album art, then the song, artist and album, which
  scroll sideways when they're too long, like a CD player's display. Elapsed
  time shows in seven-segment digits and blinks while paused. The clock and
  weather sit across the top.
- **The spectrum** reacts to anything the Pi is playing, not just AirPlay.
  While a song plays it switches to 24 bands, and its colours and the progress
  bar's come from the album art.

It's built for the TV it runs on: large type for 480-line composite video, a
slow few-pixel drift so nothing burns into the tube, and dimming overnight
(11 PM to 7 AM). The layout is drawn for 640x480 and scales to fit other
screens.

## What you need

- **A Raspberry Pi 4, 400 or 5.** Built and tested on a Pi 400. The dashboard
  runs in Chromium, which is slow on older boards.
- **Raspberry Pi OS (Trixie) with the desktop**, on the default Wayland desktop
  (labwc). Other releases aren't tested; the installer warns you if it sees one.
- **A screen and sound on the Pi's HDMI output.** For a CRT that's an
  HDMI-to-RCA (composite) converter, with its left/right audio out going into
  the stereo. The visualizer listens to the Pi's default sound output, so
  sound has to play out of the Pi itself (HDMI or a USB sound card).
- **Internet access** for the install and the weather (from Open-Meteo, free,
  no account). Without it the dashboard still runs, just without weather.
- **An iPhone, iPad or Mac** that can reach the Pi over the network. If they're
  on different VLANs or subnets, see Troubleshooting.

## Install

```bash
git clone https://github.com/LittlemoneV/mediapi-crt.git
cd mediapi-crt
./install.sh
```

Run it as your normal desktop user, not with `sudo`. It asks for your password
when it needs to install packages. The first time, it also asks for a city for
the weather, Fahrenheit or Celsius, and a 12- or 24-hour clock. The suggested
answers come from the Pi's time zone, so pressing Enter usually gets it right.
To change them later:

```bash
cd mediapi-crt && ./install.sh --reconfigure
```

To update later:

```bash
cd mediapi-crt && git pull && ./install.sh
```

Then pick the Pi (it uses its hostname) as the AirPlay speaker on your phone.
To see the dashboard without waiting for the idle timer:

```bash
~/mediapi-display/kiosk.sh start     # and: ~/mediapi-display/kiosk.sh stop
```

## Weather alerts (US)

The server checks the National Weather Service for alerts at your location
every 90 seconds.

- **Warnings** (tornado, severe thunderstorm, flash flood and other severe
  warnings): the dashboard opens and the whole screen turns into a flashing
  red alert. The stereo plays a NOAA Weather Radio style announcement: data
  bursts, the 1050 Hz attention tone, then a computer voice reading the
  warning. After that the warning stays as a scrolling banner along the
  bottom until the National Weather Service ends it. Each warning is
  announced once; updates to it aren't announced again.
- **Watches, advisories and statements** scroll quietly in amber where the
  band labels are.

The data bursts only sound like a real alert header; they carry random bits,
so they can't set off a weather radio or alert decoder.

To see and hear it without waiting for a storm:

```bash
~/mediapi-display/alert-test.sh warning     # or: advisory, clear
```

## Settings

`~/mediapi-display/config.json` is created on the first install and kept on
updates. `./install.sh --reconfigure` changes the city, units and clock for you;
edit the file for anything else.

| Setting | What it does |
|---|---|
| `city`, `region`, `country_code` | Where the weather is for, e.g. `"Columbia"`, `"South Carolina"`, `"US"`. The country also sets the date order (`SUN DEC 06` in the US, `SUN 06 DEC` in the UK). |
| `latitude`, `longitude` | Use these instead of a city name if the lookup picks the wrong place |
| `temperature_unit` | `"fahrenheit"` or `"celsius"` |
| `wind_speed_unit` | `"mph"`, `"kmh"`, `"ms"` or `"kn"` |
| `clock_24h` | `true` for a 24-hour clock |
| `weather_refresh_minutes` | How often to update the weather (minimum 5) |
| `alerts` | `false` to turn weather alerts off |
| `alert_sound` | `false` to keep warnings silent (screen only) |
| `alert_tone_seconds` | Length of the attention tone, default `8` |
| `alert_show_dashboard` | `false` to not open the dashboard when a warning comes in |

After editing it, run `systemctl --user restart mediapi-display`.

- **Idle delay:** `IDLE_SECONDS` at the top of `~/mediapi-display/idle.sh`.
  It's 120 by default. Log out and back in after changing it.
- **AirPlay name and volume:** `~/.config/shairport-sync.conf`. By default
  AirPlay always plays at full level and you set the loudness on the stereo,
  because turning the volume down digitally on the Pi costs sound quality.

## How it works

| Piece | Job |
|---|---|
| `shairport-sync` | The AirPlay receiver. It runs as a **user** service: the packaged system service starts before the desktop's PipeWire audio exists, so it has nowhere to send sound. It plays through PipeWire (the `pa` backend) rather than straight to the sound device, so PipeWire keeps the HDMI output and the visualizer can hear it. It also writes song info and cover art to a pipe. |
| `app/server.py` | A small Python server (standard library only) on `127.0.0.1:8686`. It reads that pipe, runs `cava` for the visualizer, fetches the weather and weather alerts, plays warning announcements (with `espeak-ng` for the voice) and streams it all to the page. It's local only, so nothing new is exposed on your network. |
| `cava` | Listens to whatever PipeWire is playing and outputs 24 bar heights, 30 times a second. |
| `app/index.html` | The 640x480 dashboard. |
| `swayidle` + Chromium | `idle.sh`, started from the labwc autostart, opens the page full screen in a separate Chromium profile about 10 seconds after login and whenever the desktop has been idle for 2 minutes. It closes on the next key press or mouse move, and reopens on its own if Chromium quits, so a Pi with no mouse or keyboard keeps showing it. |

Song info and art arrive as AirPlay sends them. Cover art can take a second or
two to show up after a track changes.

## CRT tips

- **Overscan:** on Trixie, the `overscan_*` lines in `config.txt` do nothing.
  Put margins on the kernel command line instead, at the end of the single
  line in `/boot/firmware/cmdline.txt`:
  ```
  video=HDMI-A-1:640x480@60,margin_left=20,margin_right=20,margin_top=20,margin_bottom=20
  ```
  Each margin can be up to 100. Reboot after each change. `HDMI-A-1` is
  HDMI0, the micro-HDMI port next to the USB-C power port on a Pi 4, 400 or 5.
  If your converter is in the other port, use `HDMI-A-2`
  (`grep . /sys/class/drm/*HDMI*/status` shows which one is connected).
  Leave off the `D`
  (force on) flag unless the TV isn't detected at all: it can keep the HDMI
  audio output from showing up, and then there's no sound and a flat visualizer.
- **640x480** is a good mode for a 4:3 tube: square pixels, so circles stay round.
- **Turn off screen blanking** (`sudo raspi-config nonint do_blanking 1`).
  When the HDMI signal sleeps, the HDMI audio stops with it.
- **Turn off Wi-Fi power saving** to avoid audio dropouts:
  ```bash
  CONN=$(nmcli -t -f NAME,DEVICE connection show --active | awk -F: '$2=="wlan0"{print $1}')
  sudo nmcli connection modify "$CONN" 802-11-wireless.powersave 2
  ```

## Troubleshooting

**The Pi shows up in AirPlay but nothing plays.** If the Pi and your phone are
on different VLANs or subnets, check the firewall between them. Classic AirPlay
isn't one-way: the receiver starts its own UDP timing traffic back to the
phone, on ports agreed during the connection, so "allow return traffic" rules
don't cover it. Allow UDP from the Pi's address to the phone's network. On
OpenWrt, for example:

```
config rule
	option name 'AirPlay-receiver-to-LAN'
	option src 'iot'
	option src_ip '192.168.20.50'   # the Pi
	option dest 'lan'
	option proto 'udp'
	option target 'ACCEPT'
```

**No song or album art.** Make sure `~/.config/shairport-sync.conf` has the
`metadata` section, then `systemctl --user restart shairport-sync`.

**Flat visualizer.** Check that `cava` is installed and that sound is coming
out of the Pi's default output. `wpctl inspect @DEFAULT_AUDIO_SINK@ | grep node.name`
should name an HDMI or USB output; `auto_null` means PipeWire found no real output.
If something else grabbed the sound device first, WirePlumber can remember the HDMI
output as switched off. Reset its saved choices:
`mv ~/.local/state/wireplumber ~/.local/state/wireplumber.old && systemctl --user restart wireplumber`
(`fuser -v /dev/snd/pcmC*p` shows who has the device).

**Logs:** `journalctl --user-unit mediapi-display --user-unit shairport-sync -f`
(on Raspberry Pi OS, user services log to the system journal)

## Uninstall

```bash
./uninstall.sh          # removes the dashboard, keeps config.json and AirPlay
./uninstall.sh --all    # removes config.json too
```

## Credits

- [Shairport Sync](https://github.com/mikebrady/shairport-sync) by Mike Brady
- [cava](https://github.com/karlstav/cava) by Karl Stavestrand
- Weather data by [Open-Meteo.com](https://open-meteo.com/) (CC BY 4.0)

## License

MIT, see [LICENSE](LICENSE).

The dot-matrix font is DotGothic16 by Fontworks, under the SIL Open Font
License ([app/fonts/OFL.txt](app/fonts/OFL.txt)).
