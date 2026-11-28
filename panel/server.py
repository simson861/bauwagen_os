#!/usr/bin/env python3
"""Bauwagen OS – Bedienfeld-Server.

Läuft auf dem Raspberry Pi und liefert die Touch-Oberfläche fürs iPad aus.
Er spricht mit
  * go-librespot (Spotify Connect, lokale HTTP-API auf 127.0.0.1:3678),
  * shairport-sync (AirPlay, meldet sich über das Hook-Skript),
  * ALSA (Gesamtlautstärke über amixer).

Nur Python-Standardbibliothek, damit auf dem Pi nichts per pip installiert
werden muss.
"""

import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(HERE, "web")
CONF_PATH = os.environ.get("BAUWAGEN_CONF", "/etc/bauwagen/bauwagen.conf")

DEFAULTS = {
    "NAME": "Bauwagen",
    "PORT": "80",
    "BIND": "0.0.0.0",
    "SPOTIFY_API": "http://127.0.0.1:3678",
    "ALSA_CARD": "",
    "ALSA_CONTROL": "",
    "MAX_VOLUME": "100",
    "LICHT_MESH": "/etc/bauwagen/mesh.json",
    "LICHT_STATE": "/var/lib/bauwagen/licht-state.json",
}

# Welche go-librespot-Endpunkte das iPad benutzen darf.
SPOTIFY_POST_ALLOWED = {
    "player/playpause",
    "player/pause",
    "player/resume",
    "player/next",
    "player/prev",
    "player/play",
    "player/seek",
    "player/shuffle_context",
    "player/repeat_context",
}
SPOTIFY_GET_ALLOWED = {
    "library/playlists",
}


def load_conf(path=CONF_PATH):
    conf = dict(DEFAULTS)
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                conf[key.strip()] = value.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    for key in DEFAULTS:
        if key in os.environ:
            conf[key] = os.environ[key]
    return conf


CONF = load_conf()


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------
# Spotify (go-librespot)
# --------------------------------------------------------------------------

def spotify_request(method, path, body=None, query="", timeout=3.0):
    """Ruft die go-librespot-API auf. Gibt (status, daten) zurück."""
    url = CONF["SPOTIFY_API"].rstrip("/") + "/" + path.lstrip("/")
    if query:
        url += "?" + query
    data = None
    headers = {}
    if method == "POST":
        data = json.dumps(body if body is not None else {}).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as err:
        return err.code, {"error": err.read().decode("utf-8", "replace")[:300]}
    except (urllib.error.URLError, OSError) as err:
        return 0, {"error": str(err)}
    if not raw:
        return status, None
    try:
        return status, json.loads(raw.decode("utf-8"))
    except ValueError:
        return status, None


def spotify_state():
    state = {"reachable": False, "session": False, "pairing": None, "status": None}
    # /auth/code beantwortet go-librespot immer sofort. Andere Abfragen
    # (z. B. "/" oder /status) bleiben unbeantwortet, solange auf die
    # Kopplung gewartet wird – deshalb zuerst hier fragen.
    code, auth = spotify_request("GET", "auth/code", timeout=1.5)
    if code == 0:
        return state
    state["reachable"] = True
    if code == 200 and auth and auth.get("code"):
        state["pairing"] = {"url": auth.get("url"), "code": auth.get("code"),
                            "expires_at": auth.get("expires_at")}
        return state

    code, status = spotify_request("GET", "status", timeout=1.5)
    if code == 200 and status:
        state["session"] = True
        state["status"] = status
    return state


# --------------------------------------------------------------------------
# AirPlay (shairport-sync meldet sich über bin/airplay-hook)
# --------------------------------------------------------------------------

AIRPLAY = {"active": False, "since": None}
AIRPLAY_LOCK = threading.Lock()
AIRPLAY_SILENCE_TIMEOUT = 30  # Sekunden ohne Ton, dann gilt AirPlay als beendet
_last_audio = [0.0]


def audio_running():
    """True, wenn gerade irgendetwas auf der Soundkarte spielt (None = unbekannt)."""
    card = CONF["ALSA_CARD"]
    if not card:
        return None
    try:
        path = os.path.join(os.environ.get("ASOUND_PROC", "/proc/asound"),
                            card, "pcm0p", "sub0", "status")
        with open(path, encoding="utf-8") as fh:
            return "RUNNING" in fh.read()
    except OSError:
        return None


def airplay_snapshot():
    """AirPlay-Zustand, mit Sicherheitsnetz: Meldet shairport-sync das Ende
    nicht (z. B. nach einem Neustart), wird es nach etwas Stille zurückgesetzt."""
    now = time.time()
    running = audio_running()
    if running:
        _last_audio[0] = now
    with AIRPLAY_LOCK:
        if AIRPLAY["active"] and running is False:
            quiet_since = max(AIRPLAY["since"] or 0, _last_audio[0])
            if now - quiet_since > AIRPLAY_SILENCE_TIMEOUT:
                log("AirPlay: seit %ds kein Ton – gilt als beendet" % AIRPLAY_SILENCE_TIMEOUT)
                AIRPLAY["active"] = False
                AIRPLAY["since"] = None
        return dict(AIRPLAY)


def set_airplay(active):
    with AIRPLAY_LOCK:
        was_active = AIRPLAY["active"]
        AIRPLAY["active"] = bool(active)
        AIRPLAY["since"] = time.time() if active else None
    if active and not was_active:
        log("AirPlay gestartet – Spotify wird pausiert")
        # Nicht zwei Quellen gleichzeitig: Spotify anhalten, falls es läuft.
        code, status = spotify_request("GET", "status", timeout=1.5)
        if code == 200 and status and not status.get("paused") and not status.get("stopped"):
            spotify_request("POST", "player/pause")
    elif not active and was_active:
        log("AirPlay beendet")


# --------------------------------------------------------------------------
# Gesamtlautstärke (ALSA)
# --------------------------------------------------------------------------

VOLUME_RE = re.compile(r"\[(\d{1,3})%\]")


def _amixer_base():
    cmd = ["amixer", "-M"]
    if CONF["ALSA_CARD"]:
        cmd += ["-c", CONF["ALSA_CARD"]]
    return cmd


def get_volume():
    if not CONF["ALSA_CONTROL"]:
        return None
    try:
        out = subprocess.run(_amixer_base() + ["sget", CONF["ALSA_CONTROL"]],
                             capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    values = [int(v) for v in VOLUME_RE.findall(out)]
    if not values:
        return None
    return round(sum(values) / len(values))


def set_volume(value):
    if not CONF["ALSA_CONTROL"]:
        return None
    limit = max(0, min(100, int(CONF["MAX_VOLUME"] or 100)))
    value = max(0, min(limit, int(value)))
    try:
        subprocess.run(_amixer_base() + ["sset", CONF["ALSA_CONTROL"], "%d%%" % value],
                       capture_output=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return None
    return get_volume()


# --------------------------------------------------------------------------
# Licht (Bluetooth Mesh, siehe licht/lights.py)
# --------------------------------------------------------------------------

_LIGHTS = {"obj": None, "error": None, "mtime": None}
_LIGHTS_LOCK = threading.Lock()


def get_lights():
    """Lädt die Lampensteuerung beim ersten Gebrauch (und nach neuem Import)."""
    path = CONF["LICHT_MESH"]
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None, "Noch keine Lampen eingerichtet (sudo licht import …)."
    with _LIGHTS_LOCK:
        if _LIGHTS["obj"] is None or _LIGHTS["mtime"] != mtime:
            try:
                from licht.lights import Lights
                _LIGHTS["obj"] = Lights(path, CONF["LICHT_STATE"], log=log)
                _LIGHTS["error"] = None
            except Exception as err:  # fehlende Bibliothek, kaputte Datei …
                _LIGHTS["obj"], _LIGHTS["error"] = None, str(err)
            _LIGHTS["mtime"] = mtime
        return _LIGHTS["obj"], _LIGHTS["error"]


def licht_state():
    lights, error = get_lights()
    if lights is None:
        return {"available": False, "error": error, "lamps": []}
    snap = lights.snapshot()
    snap.update(available=True, error=None)
    return snap


def licht_command(body):
    lights, error = get_lights()
    if lights is None:
        return 503, {"available": False, "error": error, "lamps": []}
    action = str(body.get("action") or "")
    target = body.get("target", "alle")
    try:
        if action == "status":
            snap = lights.refresh(target)
        else:
            snap = lights.command(action, target, body.get("value"),
                                  {"brightness": body.get("brightness", 100)})
    except Exception as err:
        snap = lights.snapshot()
        snap.update(available=True, error=str(err))
        return 502, snap
    snap.update(available=True, error=None)
    return 200, snap


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    server_version = "BauwagenOS/1.0"

    def log_message(self, fmt, *args):  # Ruhe im Journal
        pass

    # -- Hilfsfunktionen ---------------------------------------------------
    def send_json(self, obj, status=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 65536:
            return {}
        try:
            return json.loads(self.rfile.read(length).decode("utf-8")) or {}
        except ValueError:
            return {}

    def is_local(self):
        return self.client_address[0] in ("127.0.0.1", "::1")

    # -- GET ---------------------------------------------------------------
    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path

        if path == "/api/state":
            airplay = airplay_snapshot()
            self.send_json({
                "name": CONF["NAME"],
                "time": time.time(),
                "spotify": spotify_state(),
                "airplay": airplay,
                "volume": {"value": get_volume(),
                           "limit": int(CONF["MAX_VOLUME"] or 100),
                           "available": bool(CONF["ALSA_CONTROL"])},
            })
            return

        if path == "/api/licht":
            self.send_json(licht_state())
            return

        if path.startswith("/api/spotify/"):
            sub = path[len("/api/spotify/"):]
            if sub not in SPOTIFY_GET_ALLOWED:
                self.send_json({"error": "nicht erlaubt"}, 404)
                return
            code, data = spotify_request("GET", sub, query=parsed.query, timeout=10)
            self.send_json(data if data is not None else {}, code or 502)
            return

        self.serve_static(path)

    # -- POST --------------------------------------------------------------
    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        body = self.read_json()

        if path == "/api/volume":
            try:
                value = int(body.get("value"))
            except (TypeError, ValueError):
                self.send_json({"error": "value fehlt"}, 400)
                return
            self.send_json({"value": set_volume(value)})
            return

        if path == "/api/licht":
            status, data = licht_command(body)
            self.send_json(data, status)
            return

        if path == "/api/hook/airplay":
            if not self.is_local():
                self.send_json({"error": "nur lokal"}, 403)
                return
            set_airplay(bool(body.get("active")))
            self.send_json({"ok": True})
            return

        if path.startswith("/api/spotify/"):
            sub = path[len("/api/spotify/"):]
            if sub not in SPOTIFY_POST_ALLOWED:
                self.send_json({"error": "nicht erlaubt"}, 404)
                return
            code, data = spotify_request("POST", sub, body=body, timeout=10)
            self.send_json(data if data is not None else {"ok": 200 <= code < 300},
                           code or 502)
            return

        self.send_json({"error": "unbekannt"}, 404)

    # -- Statische Dateien -------------------------------------------------
    def serve_static(self, path):
        if path in ("", "/"):
            path = "/index.html"
        rel = os.path.normpath(urllib.parse.unquote(path)).lstrip("/\\")
        full = os.path.join(WEB_DIR, rel)
        if not os.path.abspath(full).startswith(os.path.abspath(WEB_DIR) + os.sep) \
                or not os.path.isfile(full):
            self.send_error(404)
            return
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        with open(full, "rb") as fh:
            data = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        # Kein Caching, damit Updates sofort auf dem iPad ankommen.
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main():
    mimetypes.add_type("application/javascript", ".js")
    mimetypes.add_type("text/css", ".css")
    addr = (CONF["BIND"], int(CONF["PORT"]))
    server = ThreadingHTTPServer(addr, Handler)
    server.daemon_threads = True
    log("Bauwagen-Bedienfeld läuft auf http://%s:%s" % addr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
