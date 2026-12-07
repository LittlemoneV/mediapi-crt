#!/usr/bin/env python3
"""MediaPi CRT dashboard server.

Serves a full-screen page on 127.0.0.1 that shows the clock, the weather,
the track AirPlay is playing (read from shairport-sync's metadata pipe) and
a spectrum visualizer (from cava, which listens to the PipeWire output).

Standard library only. Settings live in config.json next to this file.
"""

import base64
import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
HOST = "127.0.0.1"   # local only: the page is for the Pi's own screen
PORT = 8686
RTP_RATE = 44100     # classic AirPlay timestamps count 44.1 kHz frames


def log(msg):
    print(msg, file=sys.stderr, flush=True)


DEFAULTS = {
    "city": "",
    "region": "",
    "country_code": "US",
    "latitude": None,
    "longitude": None,
    "temperature_unit": "fahrenheit",
    "wind_speed_unit": "mph",
    "clock_24h": False,
    "metadata_pipe": "/tmp/mediapi-metadata",
    "cava_config": os.path.join(HERE, "cava.conf"),
    "weather_refresh_minutes": 15,
}


def load_config():
    cfg = dict(DEFAULTS)
    try:
        with open(os.path.join(HERE, "config.json")) as f:
            cfg.update(json.load(f))
    except FileNotFoundError:
        pass
    except ValueError as e:
        log(f"config.json is not valid JSON ({e}); using defaults")
    return cfg


CFG = load_config()


# --------------------------------------------------------------------------
# Shared state
# --------------------------------------------------------------------------

class State:
    def __init__(self):
        self.lock = threading.RLock()
        self.version = 0
        self.status = "stopped"          # playing | paused | stopped
        self.status_since = time.time()
        self.title = self.artist = self.album = self.source = ""
        self.pending = None              # metadata bundle between mdst/mden
        self.art = None                  # (bytes, content_type)
        self.art_version = 0
        self.art_time = 0.0
        self.progress = None             # {"pos": s, "dur": s, "t0": epoch}
        self.weather = None
        self.bars = []
        self.bars_time = 0.0

    def bump(self):
        self.version += 1

    def set_status(self, status):
        now = time.time()
        if status == self.status:
            return
        p = self.progress
        if p is not None:
            if self.status == "playing":          # freeze position
                p["pos"] += now - p["t0"]
            p["t0"] = now
        if status == "stopped":
            self.progress = None
        self.status = status
        self.status_since = now
        self.bump()

    def snapshot(self):
        with self.lock:
            return {
                "version": self.version,
                "server_time": time.time(),
                "status": self.status,
                "status_since": self.status_since,
                "title": self.title,
                "artist": self.artist,
                "album": self.album,
                "source": self.source,
                "has_art": self.art is not None,
                "art_version": self.art_version,
                "progress": dict(self.progress) if self.progress else None,
                "weather": self.weather,
                "clock_24h": bool(CFG.get("clock_24h")),
                "country_code": (CFG.get("country_code") or "").upper(),
            }


STATE = State()


# --------------------------------------------------------------------------
# shairport-sync metadata pipe
# --------------------------------------------------------------------------

ITEM_RE = re.compile(
    rb"<item><type>([0-9a-fA-F]{8})</type><code>([0-9a-fA-F]{8})</code>"
    rb"<length>(\d+)</length>"
    rb"(?:\s*<data encoding=\"base64\">([^<]*)</data>)?\s*</item>"
)
TRACK_FIELDS = {"minm": "title", "asar": "artist", "asal": "album"}


def sniff_image(data):
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def handle_item(kind, code, data):
    now = time.time()
    s = STATE
    with s.lock:
        if kind == "core" and code in TRACK_FIELDS:
            text = data.decode("utf-8", "replace").strip()
            field = TRACK_FIELDS[code]
            if s.pending is not None:
                s.pending[field] = text
            elif getattr(s, field) != text:
                setattr(s, field, text)
                s.bump()
            return
        if kind != "ssnc":
            return
        if code == "mdst":                      # metadata bundle starts
            s.pending = {}
        elif code == "mden":                    # metadata bundle ends
            if s.pending is None:
                return
            new = {f: s.pending.get(f, "") for f in ("title", "artist", "album")}
            s.pending = None
            old = {"title": s.title, "artist": s.artist, "album": s.album}
            if new != old:
                changed_song = (new["title"], new["artist"]) != (old["title"], old["artist"])
                s.title, s.artist, s.album = new["title"], new["artist"], new["album"]
                # Art for the new song can arrive just before or after this
                # bundle; drop the old picture only if nothing fresh came in.
                if changed_song and s.art is not None and now - s.art_time > 3:
                    s.art = None
                    s.art_version += 1
                s.bump()
        elif code == "PICT":
            ctype = sniff_image(data) if data else None
            s.art = (data, ctype) if ctype else None
            s.art_version += 1
            s.art_time = now
            s.bump()
        elif code == "prgr":                    # start/current/end RTP frames
            try:
                start, cur, end = (int(x) for x in data.decode().split("/"))
            except ValueError:
                return
            dur = ((end - start) % 2**32) / RTP_RATE
            pos = ((cur - start) % 2**32) / RTP_RATE
            s.progress = {"pos": pos, "dur": dur, "t0": now} if dur > 0 else None
            s.bump()
        elif code == "snam":                    # name of the sending device
            s.source = data.decode("utf-8", "replace").strip()
            s.bump()
        elif code in ("pbeg", "prsm"):
            s.set_status("playing")
        elif code == "pfls":
            s.set_status("paused")
        elif code in ("pend", "disc", "aend"):
            s.set_status("stopped")


def metadata_loop():
    path = CFG["metadata_pipe"]
    warned = False
    while True:
        try:
            if not os.path.exists(path):
                os.mkfifo(path, 0o660)
            if not stat.S_ISFIFO(os.stat(path).st_mode):
                if not warned:
                    log(f"{path} exists but is not a pipe; delete it and restart")
                    warned = True
                time.sleep(30)
                continue
            with open(path, "rb", buffering=0) as pipe:
                buf = b""
                while True:
                    chunk = pipe.read(65536)
                    if not chunk:               # writer closed; reopen
                        break
                    buf += chunk
                    end = 0
                    for m in ITEM_RE.finditer(buf):
                        end = m.end()
                        kind = bytes.fromhex(m.group(1).decode()).decode("latin-1")
                        code = bytes.fromhex(m.group(2).decode()).decode("latin-1")
                        payload = m.group(4)
                        try:
                            data = base64.b64decode(re.sub(rb"\s+", b"", payload)) if payload else b""
                        except ValueError:
                            data = b""
                        handle_item(kind, code, data)
                    buf = buf[end:]
                    if len(buf) > 16 * 1024 * 1024:   # never let junk pile up
                        buf = b""
        except Exception as e:  # keep the display alive whatever happens
            log(f"metadata: {e}")
        time.sleep(1)


# --------------------------------------------------------------------------
# cava visualizer
# --------------------------------------------------------------------------

def cava_loop():
    while True:
        try:
            proc = subprocess.Popen(
                ["cava", "-p", CFG["cava_config"]],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
        except FileNotFoundError:
            log("cava is not installed; the visualizer stays flat")
            time.sleep(60)
            continue
        for line in proc.stdout:
            vals = [int(p) for p in line.split(b";") if p.strip().isdigit()]
            if vals:
                with STATE.lock:
                    STATE.bars = vals
                    STATE.bars_time = time.time()
        proc.wait()
        log(f"cava exited with {proc.returncode}; restarting")
        time.sleep(3)


# --------------------------------------------------------------------------
# Weather (Open-Meteo, no API key)
# --------------------------------------------------------------------------

def http_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "MediaPi-display/1.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def resolve_location():
    lat, lon = CFG.get("latitude"), CFG.get("longitude")
    if lat is not None and lon is not None:
        return float(lat), float(lon), CFG.get("city") or ""
    city = (CFG.get("city") or "").strip()
    if not city:
        log("no city or latitude/longitude in config.json; weather disabled")
        return None
    q = urllib.parse.urlencode({"name": city, "count": 20, "language": "en", "format": "json"})
    results = http_json("https://geocoding-api.open-meteo.com/v1/search?" + q).get("results") or []
    cc = (CFG.get("country_code") or "").upper()
    region = (CFG.get("region") or "").lower()
    if cc:
        results = [r for r in results if (r.get("country_code") or "").upper() == cc] or results
    pick = next((r for r in results if region and (r.get("admin1") or "").lower() == region),
                results[0] if results else None)
    if not pick:
        log(f"could not find '{city}'; set latitude/longitude in config.json")
        return None
    return pick["latitude"], pick["longitude"], pick.get("name") or city


def fetch_weather(lat, lon, place):
    unit = CFG.get("temperature_unit", "fahrenheit")
    q = urllib.parse.urlencode({
        "latitude": lat,
        "longitude": lon,
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,"
                   "weather_code,is_day,wind_speed_10m",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "temperature_unit": unit,
        "wind_speed_unit": CFG.get("wind_speed_unit", "mph"),
        "timezone": "auto",
        "forecast_days": 1,
    })
    d = http_json("https://api.open-meteo.com/v1/forecast?" + q)
    cur, daily = d["current"], d["daily"]
    return {
        "place": place,
        "temp": cur["temperature_2m"],
        "feels": cur.get("apparent_temperature"),
        "humidity": cur.get("relative_humidity_2m"),
        "code": cur.get("weather_code", 3),
        "is_day": cur.get("is_day", 1),
        "wind": cur.get("wind_speed_10m"),
        "high": daily["temperature_2m_max"][0],
        "low": daily["temperature_2m_min"][0],
        "precip": (daily.get("precipitation_probability_max") or [None])[0],
        "unit": "°F" if unit == "fahrenheit" else "°C",
        "updated": time.time(),
    }


def weather_loop():
    loc = None
    while loc is None:
        try:
            loc = resolve_location()
            if loc is None and not (CFG.get("city") or "").strip():
                return
        except Exception as e:
            log(f"weather location lookup failed: {e}")
        if loc is None:
            time.sleep(120)
    every = max(5, int(CFG.get("weather_refresh_minutes", 15))) * 60
    while True:
        try:
            w = fetch_weather(*loc)
            with STATE.lock:
                STATE.weather = w
                STATE.bump()
            time.sleep(every)
        except Exception as e:
            log(f"weather fetch failed: {e}")
            time.sleep(120)


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "MediaPi/1.0"

    def log_message(self, *args):
        pass

    def _send(self, body, ctype, status=200):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            if path in ("/", "/index.html"):
                with open(os.path.join(HERE, "index.html"), "rb") as f:
                    self._send(f.read(), "text/html; charset=utf-8")
            elif path == "/state":
                self._send(json.dumps(STATE.snapshot()).encode(), "application/json")
            elif path == "/art":
                with STATE.lock:
                    art = STATE.art
                if art:
                    self._send(art[0], art[1])
                else:
                    self.send_error(404)
            elif path.startswith("/fonts/"):
                name = path[len("/fonts/"):]
                font = os.path.join(HERE, "fonts", name)
                if re.fullmatch(r"[A-Za-z0-9_-]+\.woff2", name) and os.path.isfile(font):
                    with open(font, "rb") as f:
                        self._send(f.read(), "font/woff2")
                else:
                    self.send_error(404)
            elif path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
            elif path == "/events":
                self.stream()
            else:
                self.send_error(404)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        sent_version, sent_at, sent_bars = -1, 0.0, 0.0
        while True:
            now = time.time()
            with STATE.lock:
                version = STATE.version
                bars_time = STATE.bars_time
                bars = STATE.bars
            out = []
            if version != sent_version or now - sent_at > 5:
                out.append(b"event: state\ndata: " + json.dumps(STATE.snapshot()).encode() + b"\n\n")
                sent_version, sent_at = version, now
            if bars_time != sent_bars:
                out.append(b"event: bars\ndata: " + json.dumps(bars, separators=(",", ":")).encode() + b"\n\n")
                sent_bars = bars_time
            if out:
                self.wfile.write(b"".join(out))
                self.wfile.flush()
            time.sleep(1 / 30)


def main():
    for target in (metadata_loop, cava_loop, weather_loop):
        threading.Thread(target=target, daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    log(f"MediaPi display on http://{HOST}:{PORT}/")
    server.serve_forever()


if __name__ == "__main__":
    main()
