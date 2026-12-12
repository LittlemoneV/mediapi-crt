#!/usr/bin/env python3
"""MediaPi CRT dashboard server.

Serves a full-screen page on 127.0.0.1 that shows the clock, the weather,
the track AirPlay is playing (read from shairport-sync's metadata pipe) and
a spectrum visualizer (from cava, which listens to the PipeWire output).

Standard library only. Settings live in config.json next to this file.
"""

import base64
import datetime
import math
import random
import shutil
import struct
import tempfile
import wave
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
    "alerts": True,               # NWS alerts (US only)
    "alert_sound": True,          # attention tone + spoken announcement for warnings
    "alert_tone_seconds": 8,
    "alert_show_dashboard": True, # open the dashboard when a new warning arrives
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
        self.alerts = []                 # from the National Weather Service
        self.test_alerts = []            # from POST /test-alert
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
                "alerts": [a for a in self.alerts + self.test_alerts if a["ends"] > time.time()],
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


LOCATION = {}          # set by weather_loop once the place is known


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
    LOCATION["loc"] = loc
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
# Weather alerts (National Weather Service, US only)
# --------------------------------------------------------------------------

NWS_UA = "mediapi-crt (https://github.com/LittlemoneV/mediapi-crt)"
ANNOUNCED_FILE = os.path.expanduser("~/.cache/mediapi-announced.json")
SPEECH_LOCK = threading.Lock()


def iso_epoch(value):
    try:
        return datetime.datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return None


def clean(text):
    return re.sub(r"\s+", " ", (text or "").replace("*", " ")).strip()


def until_text(epoch):
    t = datetime.datetime.fromtimestamp(epoch)
    if CFG.get("clock_24h"):
        return t.strftime("%H:%M %a").upper()
    return t.strftime("%I:%M %p %a").lstrip("0").upper()


def spoken_time(epoch):
    t = datetime.datetime.fromtimestamp(epoch)
    return t.strftime("%H:%M on %A") if CFG.get("clock_24h") else t.strftime("%I:%M %p %A").lstrip("0")


def is_warning(event, severity):
    e = event.lower()
    return "emergency" in e or (e.endswith("warning") and severity in ("Severe", "Extreme"))


def make_alert(aid, event, severity, area, sender, ends, description="", instruction="",
               references=(), test=False):
    warning = is_warning(event, severity)
    area = clean(area).replace(";", ",")
    until = until_text(ends)
    body = re.sub(r"^[A-Z]{6}\s+", "", clean(description))      # drop a product code like SVRCAE
    if len(body) > 600:
        body = body[:600].rsplit(" ", 1)[0] + " ..."
    tell = clean(instruction)
    if len(tell) > 300:
        tell = tell[:300].rsplit(" ", 1)[0] + " ..."
    if warning:
        text = " · ".join(x for x in (f"{event} until {until}", area, body, tell) if x)
    else:
        text = f"{event} until {until} · {area}"
    office = clean(sender).replace("NWS ", "") or "your area"
    first = re.split(r"(?<=[.!])\s", tell, 1)[0] if tell else ""
    speech = (f"The National Weather Service in {office} has issued a {event} "
              f"for {area}, until {spoken_time(ends)}. {first}")
    if test:
        speech = "This is a test. " + speech + " This was only a test."
    return {"id": aid, "event": event.upper(), "severity": severity, "warning": warning,
            "area": area, "until": until, "ends": ends, "text": text.upper(),
            "speech": speech, "refs": list(references), "test": test,
            "full_until": 0}


def fetch_alerts(lat, lon):
    url = f"https://api.weather.gov/alerts/active?point={lat:.4f},{lon:.4f}"
    req = urllib.request.Request(url, headers={"User-Agent": NWS_UA, "Accept": "application/geo+json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.load(r)
    now, out = time.time(), []
    for f in data.get("features") or []:
        p = f.get("properties") or {}
        if p.get("status") != "Actual" or p.get("messageType") == "Cancel":
            continue
        ends = iso_epoch(p.get("ends")) or iso_epoch(p.get("expires"))
        if not ends or ends < now:
            continue
        refs = [r.get("identifier") for r in p.get("references") or [] if r.get("identifier")]
        out.append(make_alert(p.get("id"), p.get("event") or "Weather Alert", p.get("severity"),
                              p.get("areaDesc"), p.get("senderName"), ends,
                              p.get("description"), p.get("instruction"), refs))
    return out


def load_announced():
    try:
        with open(ANNOUNCED_FILE) as f:
            return {k: v for k, v in json.load(f).items() if v > time.time() - 86400}
    except (OSError, ValueError):
        return {}


def save_announced(seen):
    try:
        os.makedirs(os.path.dirname(ANNOUNCED_FILE), exist_ok=True)
        with open(ANNOUNCED_FILE, "w") as f:
            json.dump(seen, f)
    except OSError as e:
        log(f"could not save announced alerts: {e}")


RATE = 22050


def tone(freq, seconds, amp=0.3):
    n = int(RATE * seconds)
    fade = int(RATE * 0.01)
    out = bytearray()
    for i in range(n):
        env = min(1.0, i / fade, (n - i) / fade)
        out += struct.pack("<h", int(32767 * amp * env * math.sin(2 * math.pi * freq * i / RATE)))
    return bytes(out)


def burst(seconds, amp=0.3):
    """Sounds like a SAME data burst (2083.3 / 1562.5 Hz at 520.83 baud), but
    carries random bits, so it isn't a real, decodable alert header."""
    baud, out, phase = 520.83, bytearray(), 0.0
    for _ in range(int(seconds * baud)):
        freq = 2083.3 if random.getrandbits(1) else 1562.5
        for _ in range(int(RATE / baud)):
            phase += 2 * math.pi * freq / RATE
            out += struct.pack("<h", int(32767 * amp * math.sin(phase)))
    return bytes(out)


def silence(seconds):
    return b"\x00\x00" * int(RATE * seconds)


def speech_audio(text):
    espeak = shutil.which("espeak-ng") or shutil.which("espeak")
    if not espeak:
        log("espeak-ng is not installed; warnings will not be read out")
        return b""
    with tempfile.NamedTemporaryFile(suffix=".wav") as f:
        subprocess.run([espeak, "-v", "en-us", "-s", "145", "-a", "160", "-w", f.name, text],
                       check=True, timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with wave.open(f.name) as w:
            frames = w.readframes(w.getnframes())
            if w.getframerate() != RATE or w.getnchannels() != 1 or w.getsampwidth() != 2:
                log("unexpected espeak audio format; skipping speech")
                return b""
    return frames


def announcement(alert):
    """Header bursts, the attention tone, the spoken message, end bursts."""
    pcm = bytearray()
    for _ in range(3):
        pcm += burst(0.9) + silence(1.0)
    pcm += tone(1050, float(CFG.get("alert_tone_seconds", 8))) + silence(1.0)
    pcm += speech_audio(alert["speech"]) + silence(1.0)
    for _ in range(3):
        pcm += burst(0.35) + silence(1.0)
    return bytes(pcm)


def play(pcm):
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        path = f.name
    try:
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(pcm)
        for player in ("pw-play", "paplay", "aplay"):
            if shutil.which(player):
                subprocess.run([player, path], timeout=300,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
        log("no audio player found (pw-play, paplay or aplay)")
    finally:
        os.unlink(path)


def announce(alert):
    """Take over the screen for the length of the announcement, then play it."""
    sound = CFG.get("alert_sound", True)
    pcm = b""
    if sound:
        try:
            pcm = announcement(alert)
        except Exception as e:
            log(f"could not build the alert announcement: {e}")
    seconds = len(pcm) / 2 / RATE
    with STATE.lock:
        alert["full_until"] = time.time() + max(25.0, seconds + 8)
        STATE.bump()
    if CFG.get("alert_show_dashboard", True):
        subprocess.Popen([os.path.join(HERE, "kiosk.sh"), "start"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if pcm:
        with SPEECH_LOCK:                    # one announcement at a time
            play(pcm)


def handle_new(alerts, seen):
    """Announce warnings not heard before (an update to one counts as heard)."""
    changed = False
    for a in alerts:
        if a["id"] in seen:
            continue
        heard = any(r in seen for r in a["refs"])
        seen[a["id"]] = a["ends"]
        changed = True
        if a["warning"] and not heard:
            log(f"new warning: {a['event']} until {a['until']}")
            threading.Thread(target=announce, args=(a,), daemon=True).start()
    return changed


def alerts_loop():
    if not CFG.get("alerts", True):
        return
    if (CFG.get("country_code") or "US").upper() != "US":
        log("weather alerts come from the US National Weather Service; skipping outside the US")
        return
    while "loc" not in LOCATION:
        time.sleep(5)
    lat, lon, _ = LOCATION["loc"]
    seen = load_announced()
    while True:
        try:
            alerts = fetch_alerts(lat, lon)
            if handle_new(alerts, seen):
                save_announced(seen)
            with STATE.lock:
                old = {a["id"]: a["full_until"] for a in STATE.alerts}
                for a in alerts:
                    a["full_until"] = old.get(a["id"], a["full_until"])
                STATE.alerts = alerts
                STATE.bump()
            time.sleep(90)
        except Exception as e:
            log(f"weather alert check failed: {e}")
            time.sleep(180)


def test_alert(kind):
    """POST /test-alert?kind=warning|advisory|clear, from alert-test.sh."""
    now = time.time()
    with STATE.lock:
        if kind == "clear":
            STATE.test_alerts = []
            STATE.bump()
            return
        if kind == "warning":
            a = make_alert(f"test-{now}", "Tornado Warning", "Extreme", "Your County; Neighboring County",
                           "NWS Test Office", now + 300,
                           "This is a test of the MediaPi weather alert display. "
                           "At 2:15 PM, a severe thunderstorm capable of producing a tornado was located "
                           "near your area, moving northeast at 30 miles per hour.",
                           "Take cover now. Move to a basement or an interior room on the lowest floor "
                           "of a sturdy building. Avoid windows.", test=True)
        else:
            a = make_alert(f"test-{now}", "Wind Advisory", "Moderate", "Your County; Neighboring County",
                           "NWS Test Office", now + 300, test=True)
        STATE.test_alerts.append(a)
        STATE.bump()
    if a["warning"]:
        threading.Thread(target=announce, args=(a,), daemon=True).start()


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

    def do_POST(self):
        url = urllib.parse.urlparse(self.path)
        if url.path != "/test-alert":
            self.send_error(404)
            return
        if self.headers.get("X-MediaPi") != "1":     # keeps web pages from triggering it
            self.send_error(403)
            return
        kind = (urllib.parse.parse_qs(url.query).get("kind") or ["warning"])[0]
        if kind not in ("warning", "advisory", "clear"):
            self.send_error(400)
            return
        test_alert(kind)
        self._send(b"ok\n", "text/plain")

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
    for target in (metadata_loop, cava_loop, weather_loop, alerts_loop):
        threading.Thread(target=target, daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    log(f"MediaPi display on http://{HOST}:{PORT}/")
    server.serve_forever()


if __name__ == "__main__":
    main()
