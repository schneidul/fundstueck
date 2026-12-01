#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Fundstück – schnelle Dateisuche mit Bordeaux-Oberfläche.

Läuft auf dem Mac (und Linux) und auf Android (in der App Termux).
Starten:   python3 fundstueck.py
Dann im Browser:  http://localhost:8765
Andere Geräte im selben WLAN können sich mit der angezeigten Adresse + PIN verbinden.
Keine Zusatzpakete nötig, kein Internet, keine Werbung.
"""
import os
import sys
import re
import json
import time
import fnmatch
import socket
import secrets
import mimetypes
import threading
import subprocess
import unicodedata
import webbrowser
import shutil
from collections import deque
from urllib.parse import urlparse, parse_qs, quote
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from http.cookies import SimpleCookie

VERSION = "1.0"
PORT = int(os.environ.get("FUNDSTUECK_PORT", "8765"))
HOME = os.path.expanduser("~")
CONF_DIR = os.path.join(HOME, ".fundstueck")
IS_MAC = sys.platform == "darwin"
IS_ANDROID = ("com.termux" in os.environ.get("PREFIX", "")) or os.path.isdir("/storage/emulated/0") and not IS_MAC
ANDROID_ROOT = "/storage/emulated/0"

# Ordner, die nie durchsucht werden (doppelte/virtuelle Dateisysteme)
SKIP_DIRS = {
    "/System/Volumes", "/dev", "/private/var/vm", "/proc", "/sys", "/net",
    "/.Spotlight-V100", "/.fseventsd", "/.DocumentRevisions-V100", "/.vol",
    "/storage/self", "/storage/emulated/legacy", "/sdcard",
}
# System-Ordner: nur mit Häkchen "Systemordner"
SYSTEM_DIRS = {
    "/System", "/Library", "/private", "/usr", "/bin", "/sbin", "/cores", "/opt",
    "/etc", "/var", "/tmp", "/snap", "/boot", "/lib", "/lib64", "/run", "/srv",
    os.path.join(HOME, "Library"),
    ANDROID_ROOT + "/Android",
}
# macOS-Pakete (sehen aus wie Dateien, sind aber Ordner) – Inhalt nur mit Häkchen "Paketinhalte"
PACKAGE_EXT = {
    ".app", ".bundle", ".framework", ".photoslibrary", ".musiclibrary", ".tvlibrary",
    ".imovielibrary", ".fcpbundle", ".plugin", ".kext", ".xcarchive", ".xcodeproj",
    ".playground", ".rtfd", ".pages", ".numbers", ".key", ".band", ".logicx", ".pkg",
    ".mpkg", ".photolibrary", ".aplibrary", ".migratedphotolibrary", ".appex",
}
# Ordnernamen, die nur mit "Systemordner" durchsucht werden (z. B. Time-Machine-Backups)
SYSTEM_NAMES = {"Backups.backupdb", ".Trashes", ".Spotlight-V100", ".fseventsd", "$RECYCLE.BIN", "System Volume Information", "LOST.DIR"}
SRV = {}

KINDS = {
    "bild": "jpg jpeg png gif heic heif webp tif tiff bmp svg raw cr2 cr3 nef arw dng psd ico avif",
    "video": "mp4 mov m4v avi mkv wmv webm mpg mpeg 3gp mts",
    "audio": "mp3 m4a aac wav aif aiff flac ogg opus wma caf mid midi amr",
    "dokument": "pdf doc docx pages txt rtf rtfd odt md xls xlsx numbers csv ods ppt pptx key odp epub",
    "archiv": "zip rar 7z tar gz tgz bz2 xz dmg iso pkg apk",
    "programm": "app exe command sh py apk",
}
KINDS = {k: set(v.split()) for k, v in KINDS.items()}


def nfc(s):
    return unicodedata.normalize("NFC", s)


def ext_of(name):
    i = name.rfind(".")
    return name[i + 1:].lower() if i > 0 else ""


# ---------------------------------------------------------------- PIN / Zugang
def _load_secret(fname, maker, check):
    os.makedirs(CONF_DIR, exist_ok=True)
    path = os.path.join(CONF_DIR, fname)
    try:
        with open(path) as fh:
            val = fh.read().strip()
        if check(val):
            return val
    except OSError:
        pass
    val = maker()
    with open(path, "w") as fh:
        fh.write(val)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return val


PIN = _load_secret("pin", lambda: "%06d" % secrets.randbelow(10 ** 6), lambda v: bool(re.fullmatch(r"\d{6}", v)))
TOKEN = _load_secret("token", lambda: secrets.token_hex(24), lambda v: len(v) == 48)
FAILS = {"n": 0}


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def device_name():
    if IS_ANDROID:
        try:
            out = subprocess.run(["getprop", "ro.product.model"], capture_output=True, text=True, timeout=2).stdout.strip()
            if out:
                return out
        except Exception:
            pass
        return "Android-Handy"
    if IS_MAC:
        try:
            out = subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True, text=True, timeout=2).stdout.strip()
            if out:
                return out
        except Exception:
            pass
    return socket.gethostname()


DEVICE = device_name()


# ---------------------------------------------------------------- Suche
def make_matcher(q, mode, case):
    flags = 0 if case else re.IGNORECASE
    if mode == "regex":
        rx = re.compile(q, flags)
        return lambda n: rx.search(n) is not None
    if mode == "wildcard":
        pat = q if any(c in q for c in "*?[") else "*" + q + "*"
        rx = re.compile(fnmatch.translate(nfc(pat)), flags)
        return lambda n: rx.match(n) is not None
    q = nfc(q)
    if not case:
        q = q.casefold()
    norm = (lambda n: n) if case else (lambda n: n.casefold())
    if mode == "starts":
        return lambda n: norm(n).startswith(q)
    if mode == "ends":
        return lambda n: norm(n).endswith(q)
    if mode == "exact":
        return lambda n: norm(n) == q
    words = q.split()
    return lambda n: all(w in norm(n) for w in words)


def _vol(path, name, internal):
    try:
        du = shutil.disk_usage(path)
        total, free = du.total, du.free
    except OSError:
        total = free = None
    return {"path": path, "name": name, "internal": internal, "total": total, "free": free}


def list_volumes():
    """Alle eingebundenen Laufwerke: interne Platte, externe Festplatten, USB-Sticks, SD-Karten, Netzlaufwerke."""
    vols = []
    if IS_ANDROID:
        if os.path.isdir(ANDROID_ROOT):
            vols.append(_vol(ANDROID_ROOT, "Interner Speicher", True))
        try:
            for d in sorted(os.listdir("/storage")):
                full = "/storage/" + d
                if d not in ("emulated", "self") and os.path.isdir(full) and os.access(full, os.R_OK):
                    vols.append(_vol(full, "Speicherkarte / USB (%s)" % d, False))
        except OSError:
            pass
        return vols
    if IS_MAC:
        vols.append(_vol("/", "Macintosh HD (intern)", True))
        try:
            for d in sorted(os.listdir("/Volumes")):
                full = "/Volumes/" + d
                if d.startswith(".") or os.path.islink(full) or not os.path.isdir(full):
                    continue
                if d.startswith("com.apple.TimeMachine"):
                    continue
                vols.append(_vol(full, nfc(d), False))
        except OSError:
            pass
        return vols
    vols.append(_vol("/", "System (/)", True))
    if os.path.isdir(HOME):
        vols.append(_vol(HOME, "Persönlicher Ordner", True))
    seen = set()
    try:
        with open("/proc/mounts") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) < 2:
                    continue
                mp = parts[1].replace("\\040", " ")
                if mp.startswith(("/media/", "/run/media/", "/mnt/")) and mp not in seen and os.access(mp, os.R_OK):
                    seen.add(mp)
                    vols.append(_vol(mp, os.path.basename(mp) or mp, False))
    except OSError:
        pass
    return vols


def roots_for(scope, custom, vols=None):
    if scope == "drives":
        r = [v for v in (vols or []) if v and os.path.isdir(v)]
        # doppelte/verschachtelte Wurzeln entfernen
        r = sorted(set(r), key=len)
        out = []
        for v in r:
            if not any(v == o or v.startswith(o.rstrip("/") + "/") for o in out):
                out.append(v)
        return out
    if scope == "custom" and custom:
        p = os.path.expanduser(custom.strip())
        return [p] if os.path.isdir(p) else []
    if scope == "all":
        if IS_ANDROID:
            r = [ANDROID_ROOT]
            try:
                for d in os.listdir("/storage"):
                    full = "/storage/" + d
                    if d not in ("emulated", "self") and os.path.isdir(full) and os.access(full, os.R_OK):
                        r.append(full)
            except OSError:
                pass
            return r
        return ["/"]
    # "home"
    if IS_ANDROID and os.path.isdir(ANDROID_ROOT):
        return [ANDROID_ROOT]
    return [HOME]


def walk_source(roots, opt, state):
    """Durchläuft das Dateisystem (breit zuerst, damit nahe Treffer zuerst kommen)."""
    queue = deque(roots)
    while queue:
        if state["stop"]:
            return
        d = queue.popleft()
        state["cur"] = d
        state["dirs"] += 1
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                name = e.name
                if not opt["hidden"] and name.startswith("."):
                    continue
                try:
                    isdir = e.is_dir(follow_symlinks=False)
                except OSError:
                    isdir = False
                yield e.path, name, isdir
                if isdir:
                    p = e.path
                    if p in SKIP_DIRS:
                        continue
                    if not opt["system"] and (p in SYSTEM_DIRS or name in SYSTEM_NAMES):
                        continue
                    if not opt["packages"] and os.path.splitext(name)[1].lower() in PACKAGE_EXT:
                        continue
                    queue.append(p)


def spotlight_source(roots, query, opt, state):
    """Nutzt den Spotlight-Index des Mac (sehr schnell, findet aber nicht alles)."""
    word = query.split()[0] if query.split() else query
    for root in roots:
        cmd = ["mdfind", "-onlyin", root, "-name", word]
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        except OSError:
            return
        state["proc"] = proc
        try:
            for line in proc.stdout:
                if state["stop"]:
                    return
                p = line.rstrip("\n")
                if not p:
                    continue
                parts = p.split("/")
                if not opt["hidden"] and any(x.startswith(".") for x in parts):
                    continue
                if not opt["system"] and any(p == s or p.startswith(s + "/") for s in SYSTEM_DIRS):
                    continue
                state["dirs"] += 1
                yield p, parts[-1], os.path.isdir(p) and not os.path.islink(p)
        finally:
            try:
                proc.kill()
            except Exception:
                pass


def kind_ok(kind, name, isdir):
    if kind == "alles":
        return True
    if kind == "ordner":
        return isdir and os.path.splitext(name)[1].lower() not in PACKAGE_EXT
    if kind == "datei":
        return not isdir or os.path.splitext(name)[1].lower() in PACKAGE_EXT
    exts = KINDS.get(kind)
    if not exts:
        return True
    e = ext_of(name)
    if kind == "programm" and isdir:
        return e == "app"
    if isdir and os.path.splitext(name)[1].lower() not in PACKAGE_EXT:
        return False
    return e in exts


# ---------------------------------------------------------------- Web-Server
class Handler(BaseHTTPRequestHandler):
    server_version = "Fundstueck/" + VERSION

    def log_message(self, *a):
        pass

    # --- Hilfen
    def is_local(self):
        return self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def authed(self):
        if self.is_local():
            return True
        c = SimpleCookie(self.headers.get("Cookie", ""))
        return "fs" in c and secrets.compare_digest(c["fs"].value, TOKEN)

    def send_bytes(self, body, ctype="text/html; charset=utf-8", code=200, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, obj, code=200):
        self.send_bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", code)

    # --- Routen
    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        path = u.path
        if path == "/manifest.json":
            return self.send_bytes(MANIFEST.encode(), "application/manifest+json")
        if path == "/icon.svg":
            return self.send_bytes(ICON_SVG.encode(), "image/svg+xml")
        if not self.authed():
            if path.startswith("/api/"):
                return self.send_json({"error": "Nicht angemeldet"}, 401)
            return self.send_bytes(login_page().encode("utf-8"))
        if path == "/":
            return self.send_bytes(APP_HTML.encode("utf-8"))
        if path == "/api/info":
            return self.api_info()
        if path == "/api/search":
            return self.api_search(qs)
        if path == "/api/file":
            return self.api_file(qs)
        if path == "/api/open":
            return self.api_open(qs)
        if path == "/api/choose":
            return self.api_choose()
        if path == "/api/volumes":
            return self.send_json({"volumes": list_volumes()})
        if path == "/api/quit":
            if not self.is_local():
                return self.send_json({"error": "Nur am eigenen Gerät möglich"}, 403)
            self.send_json({"ok": True})
            threading.Thread(target=SRV["s"].shutdown, daemon=True).start()
            return
        self.send_json({"error": "Unbekannt"}, 404)

    def do_POST(self):
        if urlparse(self.path).path != "/login":
            return self.send_json({"error": "Unbekannt"}, 404)
        n = int(self.headers.get("Content-Length", "0") or 0)
        body = parse_qs(self.rfile.read(min(n, 1000)).decode("utf-8", "replace"))
        pin = (body.get("pin", [""])[0]).strip()
        if FAILS["n"] >= 20:
            return self.send_bytes(login_page("Zu viele Fehlversuche – bitte Fundstück neu starten.").encode())
        if secrets.compare_digest(pin, PIN):
            FAILS["n"] = 0
            self.send_response(303)
            self.send_header("Location", "/")
            self.send_header("Set-Cookie", "fs=%s; Max-Age=31536000; Path=/; HttpOnly; SameSite=Lax" % TOKEN)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        FAILS["n"] += 1
        time.sleep(1)
        self.send_bytes(login_page("Falsche PIN – bitte nochmal.").encode())

    # --- API
    def api_info(self):
        local = self.is_local()
        self.send_json({
            "device": DEVICE,
            "platform": "android" if IS_ANDROID else ("mac" if IS_MAC else "linux"),
            "local": local,
            "home": ANDROID_ROOT if IS_ANDROID else HOME,
            "url": "http://%s:%d" % (lan_ip(), PORT),
            "pin": PIN if local else None,
            "canOpen": local and (IS_MAC or (not IS_ANDROID and sys.platform.startswith("linux"))),
            "canChoose": local and IS_MAC,
            "canReveal": True,
            "canQuit": local,
            "app": False,
            "spotlight": IS_MAC,
            "version": VERSION,
        })

    def api_search(self, qs):
        g = lambda k, d="": qs.get(k, [d])[0]
        q = g("q").strip()
        mode = g("mode", "contains")
        case = g("case") == "1"
        opt = {"hidden": g("hidden") == "1", "system": g("system") == "1", "packages": g("packages") == "1"}
        kind = g("kind", "alles")
        try:
            limit = max(1, min(int(g("limit", "5000")), 50000))
        except ValueError:
            limit = 5000
        try:
            minb = float(g("min") or 0) * 1024 * 1024
            maxb = float(g("max") or 0) * 1024 * 1024
            days = float(g("days") or 0)
        except ValueError:
            minb = maxb = days = 0
        cutoff = time.time() - days * 86400 if days > 0 else 0
        roots = roots_for(g("scope", "home"), g("path"), qs.get("vol", []))

        if not roots:
            msg = "Bitte mindestens ein Laufwerk auswählen." if g("scope") == "drives" else "Diesen Ordner gibt es nicht."
            return self.send_json({"error": msg}, 400)
        if not q and kind == "alles" and not (minb or maxb or cutoff):
            return self.send_json({"error": "Bitte einen Suchbegriff oder Filter eingeben."}, 400)
        try:
            match = make_matcher(q, mode, case) if q else (lambda n: True)
        except re.error as ex:
            return self.send_json({"error": "Ungültiger regulärer Ausdruck: %s" % ex}, 400)

        state = {"stop": False, "cur": "", "dirs": 0, "proc": None}
        use_spot = g("engine") == "spotlight" and IS_MAC and q and mode in ("contains", "starts", "ends", "exact")
        source = spotlight_source(roots, q, opt, state) if use_spot else walk_source(roots, opt, state)

        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.close_connection = True

        def send(obj):
            self.wfile.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
            self.wfile.flush()

        t0 = time.time()
        last = t0
        batch = []
        found = 0
        seen = 0
        limited = False
        try:
            send({"start": True, "roots": roots, "engine": "spotlight" if use_spot else "walk"})
            for path, name, isdir in source:
                seen += 1
                name = nfc(name)
                if match(name) and kind_ok(kind, name, isdir):
                    try:
                        st = os.lstat(path)
                    except OSError:
                        st = None
                    ok = True
                    size = None if (isdir or st is None) else st.st_size
                    if (minb or maxb):
                        if size is None or (minb and size < minb) or (maxb and size > maxb):
                            ok = False
                    if ok and cutoff and (st is None or st.st_mtime < cutoff):
                        ok = False
                    if ok:
                        batch.append({"p": nfc(path), "n": name, "d": isdir, "s": size,
                                      "m": int(st.st_mtime) if st else None})
                        found += 1
                        if found >= limit:
                            limited = True
                            break
                now = time.time()
                if (batch and (now - last > 0.2 or len(batch) >= 400)) or now - last > 0.5:
                    send({"r": batch, "seen": seen, "dirs": state["dirs"], "cur": nfc(state["cur"])})
                    batch = []
                    last = now
            send({"r": batch, "seen": seen, "dirs": state["dirs"], "done": True,
                  "limited": limited, "secs": round(time.time() - t0, 2)})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        finally:
            state["stop"] = True
            if state["proc"]:
                try:
                    state["proc"].kill()
                except Exception:
                    pass

    def api_file(self, qs):
        p = qs.get("p", [""])[0]
        dl = qs.get("dl", ["0"])[0] == "1"
        if not p or not os.path.isfile(p):
            return self.send_json({"error": "Datei nicht gefunden"}, 404)
        try:
            size = os.path.getsize(p)
            fh = open(p, "rb")
        except OSError as ex:
            return self.send_json({"error": "Kein Zugriff: %s" % ex}, 403)
        ctype = mimetypes.guess_type(p)[0] or "application/octet-stream"
        name = os.path.basename(p)
        start, end = 0, size - 1
        rng = self.headers.get("Range", "")
        m = re.match(r"bytes=(\d*)-(\d*)", rng)
        partial = bool(m) and size > 0
        if partial:
            if m.group(1):
                start = int(m.group(1))
                if m.group(2):
                    end = min(int(m.group(2)), size - 1)
            elif m.group(2):
                start = max(0, size - int(m.group(2)))
            if start > end:
                partial = False
                start, end = 0, size - 1
        with fh:
            self.send_response(206 if partial else 200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(max(0, end - start + 1)))
            if partial:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.send_header("Content-Disposition", "%s; filename*=UTF-8''%s" % ("attachment" if dl else "inline", quote(name)))
            self.end_headers()
            try:
                fh.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = fh.read(min(1024 * 1024, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    def api_open(self, qs):
        if not self.is_local():
            return self.send_json({"error": "Nur am eigenen Gerät möglich"}, 403)
        p = qs.get("p", [""])[0]
        how = qs.get("how", ["open"])[0]
        if not os.path.exists(p):
            return self.send_json({"error": "Nicht gefunden"}, 404)
        try:
            if IS_MAC:
                subprocess.Popen(["open", "-R", p] if how == "reveal" else ["open", p])
            else:
                target = os.path.dirname(p) if how == "reveal" else p
                subprocess.Popen(["xdg-open", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as ex:
            return self.send_json({"error": str(ex)}, 500)
        self.send_json({"ok": True})

    def api_choose(self):
        if not (self.is_local() and IS_MAC):
            return self.send_json({"error": "Nicht verfügbar"}, 403)
        script = 'POSIX path of (choose folder with prompt "Ordner für die Suche wählen")'
        try:
            out = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=600)
        except Exception as ex:
            return self.send_json({"error": str(ex)}, 500)
        path = out.stdout.strip()
        if len(path) > 1:
            path = path.rstrip("/")
        self.send_json({"path": path} if path else {"cancel": True})


# ---------------------------------------------------------------- Oberfläche
ICON_SVG = r"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#8e2a3f"/><stop offset="1" stop-color="#4a1220"/></linearGradient></defs><rect width="512" height="512" rx="112" fill="url(#g)"/><circle cx="226" cy="222" r="104" fill="none" stroke="#f6e7ea" stroke-width="40"/><path d="M302 300 L392 390" stroke="#f6e7ea" stroke-width="48" stroke-linecap="round"/><circle cx="226" cy="222" r="38" fill="#d9a5ae"/></svg>"""

MANIFEST = json.dumps({
    "name": "Fundstück", "short_name": "Fundstück", "start_url": "/", "display": "standalone",
    "background_color": "#4a1220", "theme_color": "#5e1a2b",
    "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"}],
}, ensure_ascii=False)

BASE_CSS = r"""
:root{--wine:#6b1f2e;--wine2:#4a1220;--wine3:#8e2a3f;--rose:#f6e7ea;--rose2:#ecd3d8;--bg:#fbf7f6;--panel:#ffffff;--ink:#2b1a1e;--muted:#7f6b70;--line:#eedfe2;--hl:#f3d27a55;--shadow:0 10px 30px -12px rgba(74,18,32,.35)}
@media (prefers-color-scheme:dark){:root{--bg:#160c0f;--panel:#21131a;--ink:#f4e6e9;--muted:#b495a0;--line:#3a2229;--rose:#3b1d26;--rose2:#4a2430;--hl:#c9973a55;--shadow:0 10px 30px -12px rgba(0,0,0,.7)}}
*{box-sizing:border-box}html,body{margin:0}
body{font:15px/1.4 -apple-system,BlinkMacSystemFont,"SF Pro Text","Segoe UI",Roboto,Helvetica,Arial,sans-serif;background:var(--bg);color:var(--ink);-webkit-font-smoothing:antialiased}
button,input,select{font:inherit;color:inherit}
"""

LOGIN_HTML = r"""<!doctype html><html lang="de"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#5e1a2b"><title>Fundstück – Anmelden</title><link rel="icon" href="/icon.svg"><style>__CSS__
body{min-height:100vh;display:grid;place-items:center;background:linear-gradient(160deg,#7a2236,#3d0f1b)}
.card{background:var(--panel);padding:34px 28px;border-radius:22px;width:min(92vw,360px);box-shadow:0 30px 60px -20px #000a;text-align:center}
img{width:64px;height:64px}h1{margin:12px 0 4px;font-size:24px}p{color:var(--muted);margin:0 0 20px}
input{width:100%;font-size:28px;letter-spacing:.4em;text-align:center;padding:12px;border-radius:14px;border:2px solid var(--line);background:var(--bg);outline:none}
input:focus{border-color:var(--wine3)}button{margin-top:14px;width:100%;padding:13px;border:0;border-radius:14px;background:var(--wine);color:#fff;font-weight:600;font-size:16px;cursor:pointer}
.err{color:#c23b4f;margin-top:12px;font-weight:600}</style></head><body>
<form class="card" method="post" action="/login"><img src="/icon.svg" alt=""><h1>Fundstück</h1><p>Gib die 6-stellige PIN ein, die auf __DEV__ angezeigt wird.</p>
<input name="pin" inputmode="numeric" autocomplete="one-time-code" maxlength="6" pattern="\d{6}" autofocus required><button>Verbinden</button>__ERR__</form></body></html>"""


def login_page(err=""):
    from html import escape
    return (LOGIN_HTML.replace("__CSS__", BASE_CSS).replace("__DEV__", "<b>" + escape(DEVICE) + "</b>")
            .replace("__ERR__", '<div class="err">%s</div>' % escape(err) if err else ""))


APP_HTML = r"""<!doctype html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#5e1a2b"><title>Fundstück</title>
<link rel="manifest" href="/manifest.json"><link rel="icon" href="/icon.svg"><link rel="apple-touch-icon" href="/icon.svg">
<style>__CSS__
header{background:radial-gradient(120% 140% at 0% 0%,#93304a 0%,#6b1f2e 45%,#3f0f1b 100%);color:#fff;padding:22px 22px 70px;padding-top:max(22px,env(safe-area-inset-top))}
.top{max-width:1180px;margin:0 auto;display:flex;align-items:center;gap:14px}
.top img{width:42px;height:42px;border-radius:11px;box-shadow:0 6px 18px #0005}
.top h1{margin:0;font-size:22px;letter-spacing:.2px}.top .sub{opacity:.75;font-size:13px}
.top .sp{flex:1}.top .pill+.pill{margin-left:8px}
.pill{background:#ffffff1f;border:1px solid #ffffff33;color:#fff;padding:8px 14px;border-radius:999px;cursor:pointer;font-size:13px;white-space:nowrap}
.pill:hover{background:#ffffff33}
main{max-width:1180px;margin:-52px auto 40px;padding:0 16px}
.box{background:var(--panel);border-radius:20px;box-shadow:var(--shadow);border:1px solid var(--line)}
.search{padding:14px;display:flex;gap:10px;align-items:center}
.inp{flex:1;min-width:0;display:flex;align-items:center;gap:10px;background:var(--bg);border:2px solid var(--line);border-radius:14px;padding:0 14px;transition:border .15s}
.inp:focus-within{border-color:var(--wine3)}
.inp svg{flex:none;opacity:.55}
#q{flex:1;border:0;background:none;outline:none;font-size:18px;padding:13px 0;min-width:0}
.btn{border:0;border-radius:14px;padding:13px 22px;font-weight:650;cursor:pointer;background:var(--wine);color:#fff;transition:transform .05s,background .15s}
.btn:hover{background:var(--wine3)}.btn:active{transform:scale(.97)}
.btn.stop{background:#2b1a1e}
@media (prefers-color-scheme:dark){.btn.stop{background:#5a3540}}
.opts{display:flex;flex-wrap:wrap;gap:8px 18px;padding:0 16px 14px;align-items:center}
.opt{display:flex;align-items:center;gap:8px;font-size:13px;color:var(--muted)}
.seg{display:inline-flex;background:var(--bg);border:1px solid var(--line);border-radius:11px;padding:3px;gap:2px;flex-wrap:wrap}
.seg button{border:0;background:none;padding:6px 11px;border-radius:8px;cursor:pointer;font-size:13px;color:var(--ink)}
.seg button.on{background:var(--wine);color:#fff;box-shadow:0 2px 6px #4a122055}
select,.small{background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:7px 10px;font-size:13px;outline:none}
select:focus,.small:focus{border-color:var(--wine3)}
.more{border:0;background:none;color:var(--wine3);cursor:pointer;font-size:13px;font-weight:600;padding:6px 0}
@media (prefers-color-scheme:dark){.more{color:#e7a3b2}}
#extra{display:none;border-top:1px solid var(--line);padding:14px 16px;gap:14px 26px;flex-wrap:wrap}
#extra.show{display:flex}
.chk{display:flex;align-items:center;gap:7px;font-size:14px;cursor:pointer;user-select:none}
.chk input{accent-color:var(--wine);width:17px;height:17px}
#drivesrow{display:none;padding:0 16px 14px;gap:10px;flex-wrap:wrap;align-items:center}#drivesrow.show{display:flex}
#drives{display:flex;flex-wrap:wrap;gap:10px}
.drv{display:flex;gap:10px;align-items:center;border:2px solid var(--line);background:var(--bg);border-radius:14px;padding:9px 13px 9px 11px;cursor:pointer;user-select:none;min-width:200px;transition:border .15s,background .15s}
.drv.on{border-color:var(--wine3);background:var(--rose)}
.drv .di{width:32px;height:32px;border-radius:9px;display:grid;place-items:center;font-size:17px;background:var(--rose2);flex:none}
.drv.on .di{background:var(--wine);}
.drv .dn{font-weight:650;font-size:14px;line-height:1.2}.drv .df{font-size:12px;color:var(--muted)}
.drv .meter{height:4px;border-radius:4px;background:var(--line);margin-top:5px;overflow:hidden}.drv .meter i{display:block;height:100%;background:var(--wine3)}
.drv .ck{margin-left:auto;width:20px;height:20px;border-radius:6px;border:2px solid var(--line);display:grid;place-items:center;font-size:12px;color:#fff;flex:none}
.drv.on .ck{background:var(--wine);border-color:var(--wine)}
#pathrow{display:none;padding:0 16px 14px;gap:8px}#pathrow.show{display:flex}
#path{flex:1}
.status{display:flex;align-items:center;gap:12px;margin:18px 6px 10px;color:var(--muted);font-size:13px;min-height:22px}
.status b{color:var(--ink)}
.cur{flex:1;overflow:hidden;white-space:nowrap;text-overflow:ellipsis;direction:rtl;text-align:left;opacity:.7}
.bar{height:3px;border-radius:3px;overflow:hidden;background:var(--rose);margin:0 6px 10px;visibility:hidden}
.bar.on{visibility:visible}.bar i{display:block;height:100%;width:35%;background:linear-gradient(90deg,transparent,var(--wine3),transparent);animation:sl 1.1s infinite linear}
@keyframes sl{from{transform:translateX(-100%)}to{transform:translateX(300%)}}
.list{overflow:hidden}
.row{display:grid;grid-template-columns:36px minmax(0,2.2fr) minmax(0,2.4fr) 90px 140px 40px;gap:12px;align-items:center;padding:8px 14px;border-bottom:1px solid var(--line);cursor:default}
.row:last-child{border-bottom:0}
.row.h{position:sticky;top:0;background:var(--panel);z-index:2;font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.06em;padding-top:12px;padding-bottom:10px}
.row.h span{cursor:pointer;user-select:none}.row.h span:hover{color:var(--ink)}
.row.h span.sorted{color:var(--wine3)}
@media (prefers-color-scheme:dark){.row.h span.sorted{color:#e7a3b2}}
.row:not(.h):hover{background:var(--rose)}
.row.sel{background:var(--rose2)!important}
.ic{width:34px;height:34px;border-radius:9px;display:grid;place-items:center;font-size:9.5px;font-weight:800;letter-spacing:.02em;color:#fff;text-transform:uppercase;overflow:hidden}
.nm{font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.nm mark{background:var(--hl);color:inherit;border-radius:3px;padding:0 1px}
.pa{color:var(--muted);font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;direction:rtl;text-align:left}
.pa bdi{unicode-bidi:plaintext}
.sz,.dt{color:var(--muted);font-size:13px;text-align:right;white-space:nowrap}
.dots{border:0;background:none;cursor:pointer;width:34px;height:34px;border-radius:9px;color:var(--muted);font-size:20px;line-height:1}
.dots:hover{background:var(--rose2);color:var(--ink)}
.empty{padding:60px 20px;text-align:center;color:var(--muted)}
.empty .big{font-size:42px;margin-bottom:8px;opacity:.8}
@media (max-width:760px){
 header{padding:16px 16px 62px}.top h1{font-size:19px}.top .sub{display:none}
 main{padding:0 10px;margin-top:-48px}
 .search{padding:10px;gap:8px}#q{font-size:17px;padding:11px 0}.btn{padding:12px 16px}
 .opts{padding:0 12px 12px;gap:8px}
 .pill .lbl{display:none} #drives{width:100%} .drv{flex:1 1 100%;min-width:0} .opt,.seg{max-width:100%} select{max-width:100%}
 html,body{overflow-x:hidden}
 .row{grid-template-columns:36px minmax(0,1fr) 36px;grid-template-areas:"i n d" "i p d";row-gap:1px;padding:9px 10px}
 .row.h{display:none}.row .ic{grid-area:i}.row .nm{grid-area:n}.row .pa{grid-area:p;font-size:12px}.row .dots{grid-area:d}
 .row .sz,.row .dt{display:none}
 .pa .meta{display:inline}
}
.pa .meta{display:none}
/* Aktionsmenü */
#sheetBg{position:fixed;inset:0;background:#1a080d66;backdrop-filter:blur(2px);display:none;z-index:20}
#sheet{position:fixed;z-index:21;background:var(--panel);border:1px solid var(--line);border-radius:16px;box-shadow:0 20px 50px -10px #000a;padding:8px;min-width:240px;display:none}
#sheet .t{padding:10px 12px 8px;font-weight:700;word-break:break-all;font-size:14px}
#sheet .s{padding:0 12px 10px;color:var(--muted);font-size:12px;word-break:break-all;border-bottom:1px solid var(--line);margin-bottom:6px}
#sheet button{display:flex;gap:10px;align-items:center;width:100%;text-align:left;border:0;background:none;padding:11px 12px;border-radius:10px;cursor:pointer;font-size:15px}
#sheet button:hover{background:var(--rose)}
@media (max-width:760px){#sheet{left:8px!important;right:8px;bottom:8px;top:auto!important;padding-bottom:max(8px,env(safe-area-inset-bottom))}}
/* Dialog */
#dlgBg{position:fixed;inset:0;background:#1a080d88;display:none;place-items:center;z-index:30}
#dlgBg.show{display:grid}
.dlg{background:var(--panel);border-radius:20px;padding:26px;width:min(92vw,440px);text-align:center;box-shadow:0 30px 60px -20px #000c}
.dlg h2{margin:0 0 6px}.dlg p{color:var(--muted);margin:6px 0}
.dlg .url{font:600 20px ui-monospace,Menlo,monospace;background:var(--rose);border-radius:12px;padding:12px;margin:14px 0 8px;word-break:break-all;user-select:all}
.dlg .pin{font:800 34px ui-monospace,Menlo,monospace;letter-spacing:.25em;color:var(--wine3)}
@media (prefers-color-scheme:dark){.dlg .pin{color:#e7a3b2}}
.toast{position:fixed;left:50%;bottom:24px;transform:translateX(-50%) translateY(30px);background:#2b1a1e;color:#fff;padding:10px 16px;border-radius:12px;opacity:0;transition:.25s;z-index:40;pointer-events:none;font-size:14px}
.toast.on{opacity:1;transform:translateX(-50%)}
</style></head><body>
<header><div class="top"><img src="/icon.svg" alt=""><div><h1>Fundstück</h1><div class="sub" id="devname">Dateisuche</div></div><div class="sp"></div>
<button class="pill" id="quitBtn" hidden title="Fundstück beenden">⏻<span class="lbl"> Beenden</span></button>
<button class="pill" id="connectBtn" hidden>📱<span class="lbl"> Von anderem Gerät öffnen</span></button></div></header>
<main>
<div class="box">
 <form class="search" id="form" autocomplete="off">
  <label class="inp"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg>
  <input id="q" type="search" placeholder="Dateiname suchen …" enterkeyhint="search" autofocus></label>
  <button class="btn" id="go" type="submit">Suchen</button>
 </form>
 <div class="opts">
  <div class="opt"><div class="seg" id="scope"><button type="button" data-v="home" id="scHome">Benutzerordner</button><button type="button" data-v="all" id="scAll">Ganzes Gerät</button><button type="button" data-v="drives" id="scDrives">💽 Festplatten</button><button type="button" data-v="custom">Ordner …</button></div></div>
  <div class="opt"><select id="kind" title="Art">
   <option value="alles">Alle Arten</option><option value="datei">Nur Dateien</option><option value="ordner">Nur Ordner</option>
   <option value="bild">Bilder</option><option value="video">Videos</option><option value="audio">Musik &amp; Audio</option>
   <option value="dokument">Dokumente</option><option value="archiv">Archive</option><option value="programm">Programme</option></select></div>
  <div class="opt"><select id="mode" title="Name">
   <option value="contains">Name enthält</option><option value="starts">Name beginnt mit</option><option value="ends">Name endet auf</option>
   <option value="exact">Name ist genau</option><option value="wildcard">Platzhalter (* ?)</option><option value="regex">Regulärer Ausdruck</option></select></div>
  <button type="button" class="more" id="moreBtn">Weitere Filter ▾</button>
 </div>
 <div id="drivesrow"><div id="drives"></div><button type="button" class="more" id="drvReload">↻ Laufwerke neu einlesen</button></div>
 <div id="pathrow"><input class="small" id="path" placeholder="/Pfad/zum/Ordner"><button type="button" class="pill" style="background:var(--wine);border:0" id="chooseBtn" hidden>Wählen …</button></div>
 <div id="extra">
  <div class="opt">Größe <input class="small" id="min" type="number" min="0" step="any" placeholder="min" style="width:76px"> – <input class="small" id="max" type="number" min="0" step="any" placeholder="max" style="width:76px"> MB</div>
  <div class="opt">Geändert <select id="days"><option value="">egal wann</option><option value="1">heute / 24 Std.</option><option value="7">letzte 7 Tage</option><option value="30">letzte 30 Tage</option><option value="365">letztes Jahr</option></select></div>
  <label class="chk"><input type="checkbox" id="case">Groß/klein beachten</label>
  <label class="chk"><input type="checkbox" id="hidden">Versteckte Dateien</label>
  <label class="chk"><input type="checkbox" id="system">Systemordner</label>
  <label class="chk" id="pkgWrap"><input type="checkbox" id="packages">Paketinhalte (.app usw.)</label>
  <label class="chk" id="spotWrap" hidden><input type="checkbox" id="spot">Spotlight (blitzschnell)</label>
  <div class="opt">Max. <select id="limit"><option>1000</option><option selected>5000</option><option>20000</option></select> Treffer</div>
 </div>
</div>
<div class="status"><span id="stat">Bereit.</span><span class="cur" id="cur"></span></div>
<div class="bar" id="bar"><i></i></div>
<div class="box list" id="list">
 <div class="row h"><span></span><span data-s="n">Name</span><span data-s="p">Ort</span><span data-s="s" style="text-align:right">Größe</span><span data-s="m" style="text-align:right">Geändert</span><span></span></div>
 <div id="rows"><div class="empty"><div class="big">🔎</div>Tippe einen Namen ein und drück <b>Suchen</b>.<br><span style="font-size:13px">Mehrere Wörter = alle müssen im Namen vorkommen.</span></div></div>
</div>
</main>
<div id="sheetBg"></div><div id="sheet"></div>
<div id="dlgBg"><div class="dlg"><h2>Von anderem Gerät öffnen</h2><p>Handy oder Computer im <b>selben WLAN</b> – diese Adresse im Browser öffnen:</p>
<div class="url" id="dUrl"></div><p>und diese PIN eingeben:</p><div class="pin" id="dPin"></div>
<p style="font-size:13px;margin-top:14px">Tipp am Handy: Im Browser-Menü „Zum Startbildschirm hinzufügen“ – dann ist Fundstück wie eine App.</p>
<button class="btn" style="margin-top:12px" onclick="dlgBg.classList.remove('show')">Fertig</button></div></div>
<div class="toast" id="toast"></div>
<script>
const $=s=>document.querySelector(s);
let INFO={},results=[],ctrl=null,running=false,sortKey=null,sortDir=1,lastQ='',lastMode='contains',renderPending=false,shown=0,t0=0;
const store={get(k,d){try{const v=localStorage.getItem('fs_'+k);return v===null?d:JSON.parse(v)}catch(e){return d}},set(k,v){try{localStorage.setItem('fs_'+k,JSON.stringify(v))}catch(e){}}};
let scope=store.get('scope','home');
const nf=new Intl.NumberFormat('de-DE');
function esc(s){return String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function fmtSize(b){if(b==null)return '—';if(b<1024)return b+' B';const u=['KB','MB','GB','TB'];let i=-1;do{b/=1024;i++}while(b>=1024&&i<3);return b.toLocaleString('de-DE',{maximumFractionDigits:b<10?1:0})+' '+u[i]}
function fmtDate(t){if(!t)return '';const d=new Date(t*1000),n=new Date();const same=d.toDateString()===n.toDateString();
 return same?'Heute, '+d.toLocaleTimeString('de-DE',{hour:'2-digit',minute:'2-digit'}):d.toLocaleDateString('de-DE',{day:'2-digit',month:'2-digit',year:'numeric'})+' '+d.toLocaleTimeString('de-DE',{hour:'2-digit',minute:'2-digit'})}
function niceDir(p){let d=p.slice(0,p.lastIndexOf('/'))||'/';const h=INFO.home||'';if(h&&(d===h||d.startsWith(h+'/')))d=(INFO.platform==='android'?'Handy':'~')+d.slice(h.length);return d}
const KIND={bild:['jpg','jpeg','png','gif','heic','heif','webp','tif','tiff','bmp','svg','raw','cr2','cr3','nef','arw','dng','psd','ico','avif'],video:['mp4','mov','m4v','avi','mkv','wmv','webm','mpg','mpeg','3gp','mts'],audio:['mp3','m4a','aac','wav','aif','aiff','flac','ogg','opus','wma','caf','mid','midi','amr'],
 dok:['pdf','doc','docx','pages','txt','rtf','odt','md','epub'],tab:['xls','xlsx','numbers','csv','ods'],pres:['ppt','pptx','key','odp'],archiv:['zip','rar','7z','tar','gz','tgz','bz2','xz','dmg','iso','pkg','apk'],app:['app','exe','command','sh','py']};
const COL={ordner:'#b0825a',bild:'#3f8a74',video:'#7a3d8f',audio:'#c2586e',dok:'#8e2a3f',tab:'#3e7d3f',pres:'#c2702e',archiv:'#6e6158',app:'#3b5a99',datei:'#9a8a8e'};
function extOf(n){const i=n.lastIndexOf('.');return i>0?n.slice(i+1).toLowerCase():''}
function kindOf(r){const e=extOf(r.n);if(r.d&&e!=='app'&&!['pages','numbers','key','rtfd','photoslibrary'].includes(e))return 'ordner';for(const k in KIND)if(KIND[k].includes(e))return k;return 'datei'}
function icon(r){const k=kindOf(r);if(k==='ordner')return `<div class="ic" style="background:${COL.ordner}"><svg width="18" height="18" viewBox="0 0 24 24" fill="#fff"><path d="M3 6.5A1.5 1.5 0 014.5 5h4.6l2 2h8.4A1.5 1.5 0 0121 8.5v9a1.5 1.5 0 01-1.5 1.5h-15A1.5 1.5 0 013 17.5z"/></svg></div>`;
 const e=extOf(r.n).slice(0,4)||'?';return `<div class="ic" style="background:${COL[k]}">${esc(e)}</div>`}
function hl(n){if(!lastQ||!['contains','starts','ends','exact'].includes(lastMode))return esc(n);
 const low=n.toLowerCase(),marks=new Array(n.length).fill(false);const words=lastMode==='contains'?lastQ.toLowerCase().split(/\s+/).filter(Boolean):[lastQ.toLowerCase()];
 for(const w of words){let i=lastMode==='ends'?low.lastIndexOf(w):low.indexOf(w);if(lastMode==='starts'&&i!==0)i=-1;if(i>=0&&low.length===n.length)for(let j=i;j<i+w.length;j++)marks[j]=true}
 let out='',on=false;for(let i=0;i<n.length;i++){if(marks[i]&&!on){out+='<mark>';on=true}if(!marks[i]&&on){out+='</mark>';on=false}out+=esc(n[i])}return out+(on?'</mark>':'')}
function rowHtml(r,i){const meta=r.d?'':' · '+fmtSize(r.s);return `<div class="row" data-i="${i}">${icon(r)}<div class="nm" title="${esc(r.n)}">${hl(r.n)}</div><div class="pa" title="${esc(r.p)}"><bdi>${esc(niceDir(r.p))}</bdi><span class="meta">${esc(meta)}</span></div><div class="sz">${r.d?'—':fmtSize(r.s)}</div><div class="dt">${fmtDate(r.m)}</div><button class="dots" data-i="${i}" title="Aktionen">⋯</button></div>`}
function sorted(){if(!sortKey)return results;const k=sortKey,d=sortDir;return [...results].sort((a,b)=>{let x=a[k],y=b[k];if(k==='p'){x=niceDir(a.p);y=niceDir(b.p)}if(x==null)x=-1;if(y==null)y=-1;if(typeof x==='string')return x.localeCompare(y,'de',{numeric:true,sensitivity:'base'})*d;return (x-y)*d})}
let view=[];
function render(full){const box=$('#rows');
 if(!results.length){box.innerHTML=running?'':'<div class="empty"><div class="big">🫙</div>Nichts gefunden.<br><span style="font-size:13px">Tipp: „Ganzes Gerät“ wählen oder versteckte Dateien einschließen.</span></div>';shown=0;return}
 if(full||sortKey){view=sorted();box.innerHTML=view.map(rowHtml).join('');shown=view.length;return}
 view=results;if(shown===0)box.innerHTML='';box.insertAdjacentHTML('beforeend',results.slice(shown).map((r,j)=>rowHtml(r,shown+j)).join(''));shown=results.length}
function schedule(){if(renderPending)return;renderPending=true;requestAnimationFrame(()=>{renderPending=false;render(false)})}
function setStat(done,extra){const n=results.length;$('#stat').innerHTML=`<b>${nf.format(n)}</b> Treffer`+(extra||'')}
function toast(t){const e=$('#toast');e.textContent=t;e.classList.add('on');clearTimeout(e._t);e._t=setTimeout(()=>e.classList.remove('on'),2200)}
function setRunning(on){running=on;$('#go').textContent=on?'Stopp':'Suchen';$('#go').classList.toggle('stop',on);$('#bar').classList.toggle('on',on);if(!on)$('#cur').textContent=''}
function params(){const p=new URLSearchParams({q:$('#q').value.trim(),mode:$('#mode').value,kind:$('#kind').value,scope,path:$('#path').value,
 case:$('#case').checked?1:0,hidden:$('#hidden').checked?1:0,system:$('#system').checked?1:0,packages:$('#packages').checked?1:0,
 min:$('#min').value,max:$('#max').value,days:$('#days').value,limit:$('#limit').value,engine:$('#spot').checked?'spotlight':'walk'});if(scope==='drives')for(const d of selDrives)p.append('vol',d);return p}
function saveOpts(){for(const id of ['mode','kind','days','limit','path','min','max'])store.set(id,$('#'+id).value);for(const id of ['case','hidden','system','packages','spot'])store.set(id,$('#'+id).checked);store.set('scope',scope)}
function loadOpts(){for(const id of ['mode','kind','days','limit','path','min','max']){const v=store.get(id,null);if(v!==null)$('#'+id).value=v}for(const id of ['case','hidden','system','packages','spot'])$('#'+id).checked=store.get(id,false)}
function stopSearch(){if(ctrl){ctrl.abort();ctrl=null}if(running){setRunning(false);setStat(true,' · gestoppt')}}
async function search(){
 if(running){stopSearch();return}
 saveOpts();const p=params();if(scope==='custom'&&!$('#path').value.trim()){toast('Bitte zuerst einen Ordner angeben');return}
 if(scope==='drives'&&!selDrives.size){toast('Bitte mindestens ein Laufwerk antippen');return}
 results=[];shown=0;lastQ=$('#q').value.trim();lastMode=$('#mode').value;render(true);setRunning(true);t0=performance.now();$('#stat').textContent='Suche läuft …';
 ctrl=new AbortController();const my=ctrl;
 try{const res=await fetch('/api/search?'+p,{signal:my.signal});
  if(res.status===401){location.reload();return}
  if(!res.ok){const j=await res.json().catch(()=>({}));setRunning(false);$('#stat').textContent=j.error||'Fehler';render(true);return}
  const rd=res.body.getReader(),dec=new TextDecoder();let buf='';
  for(;;){const {value,done}=await rd.read();if(done)break;buf+=dec.decode(value,{stream:true});let i;
   while((i=buf.indexOf('\n'))>=0){const line=buf.slice(0,i);buf=buf.slice(i+1);if(!line)continue;const m=JSON.parse(line);
    if(m.r&&m.r.length){results.push(...m.r);schedule()}
    if(m.cur)$('#cur').textContent=m.cur;
    if(m.done){setRunning(false);render(true);setStat(true,` · ${nf.format(m.seen)} Einträge durchsucht · ${m.secs.toLocaleString('de-DE')} s`+(m.limited?' · <b>Limit erreicht</b>':''))}
    else if(m.seen!=null)setStat(false,` · ${nf.format(m.seen)} durchsucht …`)}}
  if(running){setRunning(false);render(true)}
 }catch(e){if(e.name!=='AbortError'){setRunning(false);$('#stat').textContent='Verbindung unterbrochen.'}}
}
/* Aktionen */
function fileUrl(r,dl){return '/api/file?'+new URLSearchParams({p:r.p,dl:dl?1:0})}
async function act(how,r){hideSheet();
 if(how==='copy'){try{await navigator.clipboard.writeText(r.p)}catch(e){const t=document.createElement('textarea');t.value=r.p;document.body.appendChild(t);t.select();document.execCommand('copy');t.remove()}toast('Pfad kopiert');return}
 if(how==='folder'){$('#path').value=r.d?r.p:r.p.slice(0,r.p.lastIndexOf('/'))||'/';setScope('custom');toast('Suche jetzt in diesem Ordner');$('#q').focus();return}
 if((how==='open'||how==='reveal'||how==='share')&&INFO.canOpen){const j=await (await fetch('/api/open?'+new URLSearchParams({p:r.p,how}))).json();if(j.error)toast(j.error);return}
 if(how==='view')window.open(fileUrl(r,false),'_blank');
 if(how==='dl'){const a=document.createElement('a');a.href=fileUrl(r,true);a.download=r.n;document.body.appendChild(a);a.click();a.remove()}}
function showSheet(i,x,y){const r=view[i];if(!r)return;document.querySelectorAll('.row.sel').forEach(e=>e.classList.remove('sel'));const row=document.querySelector(`.row[data-i="${i}"]`);row&&row.classList.add('sel');
 const b=[];const mac=INFO.platform==='mac';
 if(INFO.canOpen){b.push(['open','↗︎','Öffnen']);if(INFO.canReveal)b.push(['reveal','📂',mac?'Im Finder zeigen':'Ordner öffnen'])}
 if(!r.d){if(!INFO.canOpen)b.push(['view','👁','Ansehen / öffnen']);if(INFO.app)b.push(['share','📤','Teilen …']);else b.push(['dl','⬇︎','Herunterladen'])}
 b.push(['folder','🔎',r.d?'In diesem Ordner suchen':'Im selben Ordner suchen']);b.push(['copy','📋','Pfad kopieren']);
 const s=$('#sheet');s.innerHTML=`<div class="t">${esc(r.n)}</div><div class="s">${esc(r.p)}${r.d?'':' · '+fmtSize(r.s)}${r.m?' · '+fmtDate(r.m):''}</div>`+b.map(([h,ic,t])=>`<button data-h="${h}"><span style="width:22px;text-align:center">${ic}</span>${t}</button>`).join('');
 s.onclick=e=>{const bt=e.target.closest('button');if(bt)act(bt.dataset.h,r)};
 s.style.display='block';$('#sheetBg').style.display='block';
 const w=s.offsetWidth,h=s.offsetHeight;s.style.left=Math.max(8,Math.min(x-w+20,innerWidth-w-8))+'px';s.style.top=Math.max(8,Math.min(y+8,innerHeight-h-8))+'px'}
function hideSheet(){$('#sheet').style.display='none';$('#sheetBg').style.display='none';document.querySelectorAll('.row.sel').forEach(e=>e.classList.remove('sel'))}
$('#sheetBg').onclick=hideSheet;
$('#rows').addEventListener('click',e=>{const row=e.target.closest('.row');if(!row)return;const i=+row.dataset.i;const r=view[i];
 if(e.target.closest('.dots')||matchMedia('(max-width:760px)').matches||!INFO.canOpen){const bb=(e.target.closest('.dots')||row).getBoundingClientRect();showSheet(i,e.target.closest('.dots')?bb.right:e.clientX,e.target.closest('.dots')?bb.bottom:e.clientY);return}
 document.querySelectorAll('.row.sel').forEach(x=>x.classList.remove('sel'));row.classList.add('sel')});
$('#rows').addEventListener('dblclick',e=>{const row=e.target.closest('.row');if(!row||e.target.closest('.dots'))return;const r=view[+row.dataset.i];if(INFO.canOpen)act('open',r)});
$('#rows').addEventListener('contextmenu',e=>{const row=e.target.closest('.row');if(!row)return;e.preventDefault();showSheet(+row.dataset.i,e.clientX,e.clientY)});
document.querySelectorAll('.row.h span[data-s]').forEach(sp=>sp.onclick=()=>{const k=sp.dataset.s;if(sortKey===k)sortDir=-sortDir;else{sortKey=k;sortDir=(k==='s'||k==='m')?-1:1}
 document.querySelectorAll('.row.h span').forEach(x=>{x.classList.remove('sorted');x.textContent=x.textContent.replace(/ [▲▼]$/,'')});sp.classList.add('sorted');sp.textContent+=sortDir>0?' ▲':' ▼';render(true)});
/* Bedienelemente */
function setScope(v){scope=v;document.querySelectorAll('#scope button').forEach(b=>b.classList.toggle('on',b.dataset.v===v));$('#pathrow').classList.toggle('show',v==='custom');$('#drivesrow').classList.toggle('show',v==='drives');store.set('scope',v);if(v==='drives')loadDrives()}
let DRIVES=[],selDrives=new Set(store.get('drives',[]));
async function loadDrives(){try{DRIVES=(await (await fetch('/api/volumes')).json()).volumes||[]}catch(e){DRIVES=[]}
 const known=new Set(DRIVES.map(d=>d.path));if(![...selDrives].some(p=>known.has(p))){selDrives=new Set(DRIVES.filter(d=>!d.internal).map(d=>d.path));if(!selDrives.size&&DRIVES[0])selDrives.add(DRIVES[0].path)}
 renderDrives()}
function renderDrives(){const box=$('#drives');if(!DRIVES.length){box.innerHTML='<span class="opt">Keine Laufwerke gefunden.</span>';return}
 box.innerHTML=DRIVES.map((d,i)=>{const used=d.total?Math.round((d.total-d.free)/d.total*100):0;const on=selDrives.has(d.path);
  const ic=d.internal?'🖥️':(/karte|sd/i.test(d.name)?'💾':'💽');
  return `<div class="drv${on?' on':''}" data-i="${i}" title="${esc(d.path)}"><div class="di">${ic}</div><div style="min-width:0;flex:1"><div class="dn">${esc(d.name)}</div><div class="df">${d.total?fmtSize(d.free)+' frei von '+fmtSize(d.total):esc(d.path)}</div>${d.total?`<div class="meter"><i style="width:${used}%"></i></div>`:''}</div><div class="ck">${on?'✓':''}</div></div>`}).join('');
 box.querySelectorAll('.drv').forEach(el=>el.onclick=()=>{const p=DRIVES[+el.dataset.i].path;selDrives.has(p)?selDrives.delete(p):selDrives.add(p);store.set('drives',[...selDrives]);renderDrives()})}
$('#drvReload').onclick=()=>loadDrives();
document.querySelectorAll('#scope button').forEach(b=>b.onclick=()=>setScope(b.dataset.v));
$('#form').onsubmit=e=>{e.preventDefault();search()};
document.addEventListener('keydown',e=>{if(e.key==='Escape'){if($('#sheet').style.display==='block')hideSheet();else if(running)stopSearch()}
 if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='f'){e.preventDefault();$('#q').focus();$('#q').select()}});
$('#moreBtn').onclick=()=>{const x=$('#extra').classList.toggle('show');$('#moreBtn').textContent=x?'Weniger Filter ▴':'Weitere Filter ▾';store.set('more',x)};
$('#chooseBtn').onclick=async()=>{toast('Ordnerauswahl ist am Mac geöffnet …');const j=await (await fetch('/api/choose')).json();if(j.path){$('#path').value=j.path;store.set('path',j.path)}};
$('#quitBtn').onclick=async()=>{if(!confirm('Fundstück beenden?'))return;try{await fetch('/api/quit')}catch(e){}document.body.innerHTML='<div class="empty" style="padding-top:120px"><div class="big">🍷</div><b>Fundstück ist beendet.</b><br>Du kannst dieses Fenster schließen.</div>'};
$('#connectBtn').onclick=()=>{$('#dUrl').textContent=INFO.url;$('#dPin').textContent=INFO.pin;$('#dlgBg').classList.add('show')};
(async function init(){loadOpts();if(store.get('more',false)){$('#extra').classList.add('show');$('#moreBtn').textContent='Weniger Filter ▴'}
 try{INFO=await (await fetch('/api/info')).json()}catch(e){}
 const plat=INFO.platform;$('#devname').textContent='Dateisuche auf '+(INFO.device||'diesem Gerät');document.title='Fundstück – '+(INFO.device||'');
 if(plat==='android'){$('#scHome').textContent='Handyspeicher';$('#scAll').textContent='Alles';$('#scDrives').textContent='💾 SD / USB';$('#pkgWrap').hidden=true;$('#spotWrap').hidden=true}
 else if(plat==='mac'){$('#scAll').textContent='Ganzer Mac'}
 if(INFO.local&&INFO.pin)$('#connectBtn').hidden=false;
 if(INFO.canQuit)$('#quitBtn').hidden=false;
 if(INFO.canChoose)$('#chooseBtn').hidden=false;
 if(INFO.spotlight)$('#spotWrap').hidden=false;
 setScope(scope)})();
</script></body></html>""".replace("__CSS__", BASE_CSS)


# ---------------------------------------------------------------- Start
def main():
    no_browser = "--kein-browser" in sys.argv or "--no-browser" in sys.argv
    local_url = "http://localhost:%d" % PORT
    try:
        srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    except OSError:
        print("Fundstück läuft schon – öffne", local_url)
        if not no_browser:
            webbrowser.open(local_url)
        return
    srv.daemon_threads = True
    SRV["s"] = srv
    line = "─" * 52
    print("\n  🍷  Fundstück %s läuft auf: %s\n  %s" % (VERSION, DEVICE, line))
    print("  Hier öffnen:            %s" % local_url)
    print("  Von anderem Gerät:      http://%s:%d   (gleiches WLAN)" % (lan_ip(), PORT))
    print("  PIN:                    %s" % PIN)
    print("  %s\n  Beenden: Strg+C drücken oder dieses Fenster schließen.\n" % line)
    if IS_ANDROID and not os.access(ANDROID_ROOT, os.R_OK):
        print("  ⚠  Kein Zugriff auf den Handyspeicher – bitte einmal  termux-setup-storage  ausführen.\n")
    if not no_browser:
        def _open():
            time.sleep(0.6)
            if IS_ANDROID:
                try:
                    subprocess.Popen(["termux-open-url", local_url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return
                except OSError:
                    pass
            webbrowser.open(local_url)
        threading.Thread(target=_open, daemon=True).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    print("\n  Fundstück beendet. Bis bald!\n")


if __name__ == "__main__":
    main()
