#!/usr/bin/env python3
"""Rizobox soil sensor logger: live view of 6 sensors, daily CSV, pushed to GitHub (data/sensors).

The window is a local web page (ui/index.html) shown in a Chromium app window.
Options: [config.json] [--no-window]
"""
import collections
import csv
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from modbus_io import load_config, make_client, read_all_sensors, DEFAULT_CONFIG
from host_push import HostReceiver, readings_from_channels

_args = [a for a in sys.argv[1:] if not a.startswith("--")]
CONFIG_PATH = _args[0] if _args else DEFAULT_CONFIG


class Logger:
    def __init__(self, cfg):
        self.cfg = cfg
        self.data_dir = resolve_path(cfg.get("data_dir", "data/sensors"))
        os.makedirs(self.data_dir, exist_ok=True)

    def path_for_today(self):
        return os.path.join(self.data_dir, dt.date.today().isoformat() + ".csv")

    def header(self):
        cols = ["timestamp"]
        for i, s in enumerate(self.cfg["sensors"], 1):
            cols += [f"s{i}_temp_C", f"s{i}_hum_pct", f"s{i}_ec_uScm"]
        return cols

    def append(self, readings, when=None):
        when = when or dt.datetime.now()
        path = self.path_for_today()  # a new file is created automatically each day
        new = not os.path.exists(path)
        with open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(self.header())
            row = [when.strftime("%Y-%m-%d %H:%M:%S")]
            for r in readings:
                row += ["" if r[k] is None else r[k] for k in ("temp", "hum", "ec")]
            w.writerow(row)
        return path


    def append_history(self, records):
        """records: list of (datetime on the host's clock, channel, v1_raw, v2_raw)."""
        path = os.path.join(self.data_dir, "host_history.csv")
        new = not os.path.exists(path)
        with open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["host_clock_time", "channel", "value1_raw", "value2_raw"])
            for t, ch, v1, v2 in records:
                w.writerow([t.strftime("%Y-%m-%d %H:%M:%S"), ch, v1, v2])


APP_DIR = os.path.dirname(os.path.abspath(__file__))
_sync_lock = threading.Lock()


def resolve_path(p):
    """'~/x' -> home, relative paths -> inside the app/repo folder."""
    p = os.path.expanduser(p)
    return p if os.path.isabs(p) else os.path.join(APP_DIR, p)


def _git(args, timeout=120):
    return subprocess.run(["git"] + args, cwd=APP_DIR, capture_output=True, text=True, timeout=timeout)


def git_sync(cfg):
    """Commit new CSVs in data_dir and push them to GitHub. Returns (ok, message)."""
    data_dir = resolve_path(cfg.get("data_dir", "data/sensors"))
    rel = os.path.relpath(data_dir, APP_DIR)
    if rel.startswith(".."):
        return False, "data_dir must be inside the repo folder for git sync"
    ident = []
    if _git(["config", "user.email"]).returncode != 0:
        ident = ["-c", "user.name=Rizobox Pi", "-c", "user.email=rizobox-pi@users.noreply.github.com"]
    _git(["add", "--", rel])
    if _git(["diff", "--cached", "--quiet"]).returncode != 0:
        c = _git(ident + ["commit", "-m", f"Sensor data {dt.datetime.now():%Y-%m-%d %H:%M}", "--", rel])
        if c.returncode != 0:
            return False, "git commit failed: " + (c.stderr or c.stdout).strip()[-200:]
    # bring in code updates first, so the push is never rejected
    pl = _git(ident + ["pull", "--rebase", "--autostash", "-q"], timeout=180)
    if pl.returncode != 0:
        _git(["rebase", "--abort"])
        return False, "git pull failed: " + pl.stderr.strip()[-200:]
    ps = _git(["push", "-q"], timeout=180)
    if ps.returncode != 0:
        return False, "git push failed (check the Pi's GitHub key, see README): " + ps.stderr.strip()[-160:]
    return True, "Pushed to GitHub"


def rclone_sync(cfg):
    """Copy the data folder to a cloud remote with rclone. Returns (ok, message)."""
    sync = cfg.get("sync", {})
    if not shutil.which("rclone"):
        return False, "rclone is not installed (see README)"
    local = resolve_path(sync.get("local_dir", cfg.get("data_dir", "data/sensors")))
    cmd = ["rclone"] + list(sync.get("rclone_args", ["copy", "--update"])) + [local, sync["remote"]]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return False, "rclone timed out"
    if p.returncode == 0:
        return True, "Synced with rclone"
    return False, (p.stderr.strip().splitlines() or ["rclone failed"])[-1]


def run_sync(cfg):
    sync = cfg.get("sync", {})
    if not sync.get("enabled", True):
        return False, "Sync disabled in config.json"
    if not _sync_lock.acquire(blocking=False):
        return False, "A sync is already running"
    try:
        if sync.get("method", "git") == "rclone":
            return rclone_sync(cfg)
        return git_sync(cfg)
    except subprocess.TimeoutExpired:
        return False, "sync timed out (no network?)"
    finally:
        _sync_lock.release()


# ---------- app engine: reads sensors, auto-saves, syncs (no UI code here) ----------
class Engine:
    def __init__(self, cfg):
        self.cfg = cfg
        self.logger = Logger(cfg)
        self.client = None
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.last = None                      # (datetime, rows) of the last good read
        self.read_error = None
        self.history = collections.deque(maxlen=3000)   # (datetime, rows) for the charts
        self.saved = {"text": "Nothing saved yet", "level": "idle", "at": None}
        self.syncing = False
        self.next_auto = None
        self.last_auto_sync = None
        self.last_seen = time.time()          # last time a window asked for data
        self.receiver = None
        if cfg["connection"].get("mode") == "host_push":
            hist = self.logger.append_history if cfg.get("save_host_history", True) else None
            raw = os.path.join(self.logger.data_dir, "..", "raw_frames.log") if cfg.get("log_raw_frames") else None
            self.receiver = HostReceiver(int(cfg["connection"].get("listen_port", 2404)),
                                         on_history=hist, raw_log=raw)
        self._load_today()

    def start(self):
        if self.receiver:
            self.receiver.start()
        mins = float(self.cfg.get("auto_save_minutes", 0) or 0)
        if mins > 0:
            self.next_auto = dt.datetime.now() + dt.timedelta(minutes=mins)
        threading.Thread(target=self._poll_loop, daemon=True).start()
        threading.Thread(target=self._auto_loop, daemon=True).start()

    def _load_today(self):
        """Show today's saved rows in the charts right away (read only)."""
        path = self.logger.path_for_today()
        if not os.path.exists(path):
            return
        try:
            with open(path, newline="", encoding="utf-8") as f:
                for rec in csv.DictReader(f):
                    t = dt.datetime.strptime(rec["timestamp"], "%Y-%m-%d %H:%M:%S")
                    rows = []
                    for i in range(1, len(self.cfg["sensors"]) + 1):
                        r = {}
                        for k, col in (("temp", f"s{i}_temp_C"), ("hum", f"s{i}_hum_pct"), ("ec", f"s{i}_ec_uScm")):
                            v = rec.get(col)
                            r[k] = float(v) if v not in (None, "") else None
                        r["error"] = None
                        rows.append(r)
                    self.history.append((t, rows))
        except Exception:  # noqa: BLE001  (a damaged file must not stop the app)
            pass

    # ----- reading -----
    def read_once(self):
        if self.receiver:
            latest, t = self.receiver.snapshot()
            if self.receiver.error:
                raise IOError(self.receiver.error)
            if not latest:
                raise IOError("host connected, waiting for its first reading" if self.receiver.connected
                              else "waiting for the host to connect (Pi must be 192.168.0.30)")
            rows = readings_from_channels(self.cfg, latest)
            age = (dt.datetime.now() - t).total_seconds()
            if age > float(self.cfg.get("stale_after_s", 600)):
                for r in rows:
                    r["error"] = f"no new data from host for {int(age // 60)} min"
            return rows
        try:
            if self.client is None:
                self.client = make_client(self.cfg["connection"])
            if not self.client.connected and not self.client.connect():
                raise IOError("cannot open " + str(self.cfg["connection"].get("port") or self.cfg["connection"].get("tcp_host")))
            return read_all_sensors(self.client, self.cfg)
        except Exception:
            try:
                if self.client:
                    self.client.close()
            except Exception:  # noqa: BLE001
                pass
            self.client = None
            raise

    def _poll_loop(self):
        while not self.stop.is_set():
            try:
                rows = self.read_once()
                now = dt.datetime.now()
                with self.lock:
                    self.last, self.read_error = (now, rows), None
                    if not all(r.get("temp") is None for r in rows):
                        self.history.append((now, rows))
            except Exception as e:  # noqa: BLE001
                with self.lock:
                    self.read_error = str(e)
            self.stop.wait(float(self.cfg.get("poll_interval_s", 5)))

    # ----- saving / sync (same rules as before) -----
    def save(self):
        with self.lock:
            last = self.last
        if not last or all(r["temp"] is None for r in last[1]):
            return None
        return self.logger.append(last[1], last[0])

    def _set_saved(self, text, level):
        with self.lock:
            self.saved = {"text": text, "level": level, "at": dt.datetime.now().strftime("%H:%M")}

    def _sync_bg(self):
        def work():
            ok, msg = run_sync(self.cfg)
            with self.lock:
                self.syncing = False
            self._set_saved(msg, "ok" if ok else "err")
        with self.lock:
            self.syncing = True
        threading.Thread(target=work, daemon=True).start()

    def save_and_sync(self):
        path = self.save()
        if path is None:
            self._set_saved("No valid reading yet, nothing saved", "warn")
            return False
        self._set_saved(f"Saved to {os.path.basename(path)}, syncing…", "busy")
        self._sync_bg()
        return True

    def _auto_loop(self):
        while not self.stop.wait(1):
            if self.next_auto and dt.datetime.now() >= self.next_auto:
                mins = float(self.cfg.get("auto_save_minutes", 0))
                self.next_auto = dt.datetime.now() + dt.timedelta(minutes=mins)
                path = self.save()
                if path:
                    now = dt.datetime.now()
                    every = float(self.cfg.get("sync", {}).get("auto_sync_minutes", 60))
                    if self.last_auto_sync is None or (now - self.last_auto_sync).total_seconds() >= every * 60 - 5:
                        self.last_auto_sync = now
                        self._set_saved(f"Auto-saved to {os.path.basename(path)}, syncing…", "busy")
                        self._sync_bg()
                    else:
                        self._set_saved(f"Auto-saved to {os.path.basename(path)}", "ok")

    def open_folder(self):
        subprocess.Popen(["xdg-open", self.logger.data_dir])

    # ----- state for the window -----
    def state(self):
        self.last_seen = time.time()
        with self.lock:
            last, err, hist = self.last, self.read_error, list(self.history)
            saved, syncing = dict(self.saved), self.syncing
        sensors = []
        for i, s in enumerate(self.cfg["sensors"]):
            chans = sorted({m.get("channel") for m in (s.get("temp"), s.get("hum"), s.get("ec"))
                            if isinstance(m, dict) and isinstance(m.get("channel"), int)})
            if not chans and isinstance(s.get("channel"), int):
                chans = [s["channel"]]
            r = last[1][i] if last and i < len(last[1]) else None
            sensors.append({
                "name": s.get("name", f"Sensor {i + 1}"),
                "channels": chans,
                "temp": r and r.get("temp"), "hum": r and r.get("hum"), "ec": r and r.get("ec"),
                "error": r and r.get("error"),
            })
        # charts: today's points, thinned to at most 60 per series
        today = dt.date.today()
        hist = [h for h in hist if h[0].date() == today]
        step = max(1, len(hist) // 60)
        pts = hist[::step][-60:]
        series = {"t": [h[0].strftime("%H:%M") for h in pts]}
        for k in ("temp", "hum", "ec"):
            series[k] = [[(h[1][i].get(k) if i < len(h[1]) else None) for h in pts]
                         for i in range(len(self.cfg["sensors"]))]
        left = None
        if self.next_auto:
            left = max(0, int((self.next_auto - dt.datetime.now()).total_seconds()))
        return {
            "sensors": sensors,
            "updated": last[0].strftime("%H:%M:%S") if last else None,
            "error": err,
            "saved": saved,
            "syncing": syncing,
            "next_auto_s": left,
            "auto_minutes": float(self.cfg.get("auto_save_minutes", 0) or 0),
            "data_dir": os.path.relpath(self.logger.data_dir, APP_DIR),
            "history": series,
        }

    def close(self):
        self.stop.set()
        try:
            if self.client:
                self.client.close()
        except Exception:  # noqa: BLE001
            pass


# ---------- local web server for the window ----------
UI_DIR = os.path.join(APP_DIR, "ui")


def make_handler(engine):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/api/state":
                return self._send(200, engine.state())
            if path in ("/", "/index.html"):
                with open(os.path.join(UI_DIR, "index.html"), "rb") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if self.path == "/api/save":
                return self._send(200, {"ok": engine.save_and_sync()})
            if self.path == "/api/open-folder":
                engine.open_folder()
                return self._send(200, {"ok": True})
            self._send(404, {"error": "not found"})

    return Handler


def find_browser():
    for name in ("chromium-browser", "chromium", "google-chrome", "google-chrome-stable"):
        p = shutil.which(name)
        if p:
            return p
    return None


def open_window(url, cfg):
    """Open the UI as an app window (Chromium without tabs or address bar)."""
    br = find_browser()
    if not br:
        import webbrowser
        webbrowser.open(url)
        return None
    profile = os.path.expanduser("~/.config/rizobox-window")
    args = [br, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
            "--no-default-browser-check", "--disable-features=Translate", "--password-store=basic",
            "--hide-crash-restore-bubble", "--disable-session-crashed-bubble",
            "--class=Rizobox", "--start-fullscreen" if cfg.get("fullscreen") else "--start-maximized"]
    return subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main():
    cfg = load_config(CONFIG_PATH)
    port = int(cfg.get("ui_port", 8765))
    url = f"http://127.0.0.1:{port}/"
    engine = Engine(cfg)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(engine))
    except OSError:
        # already running: just bring up another window on it
        print("Rizobox is already running, opening its window.")
        open_window(url, cfg)
        return
    engine.start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"Rizobox running at {url}")
    if "--no-window" not in sys.argv:
        open_window(url, cfg)
        engine.last_seen = time.time() + 60   # give the window time to start
    try:
        # keep running while a window is open (it asks for data every 2 s)
        while "--no-window" in sys.argv or time.time() - engine.last_seen < 20:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        engine.close()
        server.shutdown()


if __name__ == "__main__":
    main()
