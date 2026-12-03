#!/usr/bin/env python3
"""Rizobox soil sensor logger: live view of 6 sensors, daily CSV, pushed to GitHub (data/sensors)."""
import csv
import datetime as dt
import os
import queue
import shutil
import subprocess
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont

from modbus_io import load_config, make_client, read_all_sensors, DEFAULT_CONFIG
from host_push import HostReceiver, readings_from_channels

CONFIG_PATH = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_CONFIG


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


# ---------- look & feel (Apple-style light theme) ----------
C = {
    "bg": "#F2F2F7",        # grouped background
    "card": "#FFFFFF",
    "text": "#1C1C1E",
    "text2": "#8E8E93",     # secondary label
    "sep": "#E5E5EA",
    "fill": "#E9E9EE",      # secondary button / track
    "blue": "#007AFF",
    "blue_hi": "#0063D1",
    "green": "#34C759",
    "orange": "#FF9500",
    "red": "#FF3B30",
    "temp": "#FF9500",
    "hum": "#32ADE6",
    "ec": "#AF52DE",
}
TINT = {"ok": ("#E3F7E8", "#248A3D"), "warn": ("#FFF1DC", "#C25E00"), "err": ("#FFE5E3", "#D70015"),
        "idle": ("#E9E9EE", "#636366")}
DOT = {"ok": C["green"], "warn": C["orange"], "err": C["red"], "idle": C["text2"]}
METRICS = [("temp", "Temperature", "°C", "{:.1f}"),
           ("hum", "Moisture", "%", "{:.1f}"),
           ("ec", "Conductivity", "µS/cm", "{:.0f}")]


def pick_font(root):
    have = set(tkfont.families(root))
    for f in ("SF Pro Display", "SF Pro Text", "Inter", "Inter Display", "Noto Sans", "Piboto",
              "Roboto", "Cantarell", "DejaVu Sans"):
        if f in have:
            return f
    return "TkDefaultFont"


def round_rect(cv, x1, y1, x2, y2, r, **kw):
    r = max(0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return cv.create_polygon(pts, smooth=True, splinesteps=24, **kw)


class Card(tk.Canvas):
    """White rounded card; put widgets in .body."""

    def __init__(self, master, radius=18, pad=20, color=None, **kw):
        super().__init__(master, bg=master["bg"], highlightthickness=0, bd=0, **kw)
        self.radius, self.pad, self.color = radius, pad, color or C["card"]
        self.body = tk.Frame(self, bg=self.color)
        self._win = self.create_window(pad, pad, window=self.body, anchor="nw")
        self.bind("<Configure>", self._redraw)
        self.body.bind("<Configure>", self._fit)

    def set_pad(self, pad):
        if pad != self.pad:
            self.pad = pad
            self.coords(self._win, pad, pad)
            self.itemconfigure(self._win, width=max(1, self.winfo_width() - 2 * pad))
            self._fit()

    def _fit(self, _e=None):
        h = self.body.winfo_reqheight() + 2 * self.pad
        if int(self["height"]) != h:
            self.configure(height=h)

    def _redraw(self, e):
        self.delete("bg")
        # soft shadow, then the card
        round_rect(self, 1, 2, e.width - 1, e.height - 1, self.radius, fill="#E6E6EB", outline="", tags="bg")
        round_rect(self, 0, 0, e.width - 1, e.height - 3, self.radius, fill=self.color, outline="", tags="bg")
        self.tag_lower("bg")
        self.itemconfigure(self._win, width=max(1, e.width - 2 * self.pad))


class PillButton(tk.Canvas):
    def __init__(self, master, text, command, font, primary=True, width=None, height=44):
        super().__init__(master, bg=master["bg"], highlightthickness=0, bd=0, height=height, cursor="hand2")
        self.text, self.command, self.font, self.primary = text, command, font, primary
        self.enabled, self.hover, self.down = True, False, False
        self.base_w, self.base_h = width or tkfont.Font(font=font).measure(text) + 2 * 26, height
        self.h = height
        self.configure(width=self.base_w)
        for ev, fn in (("<Enter>", lambda e: self._set(hover=True)), ("<Leave>", lambda e: self._set(hover=False, down=False)),
                       ("<ButtonPress-1>", lambda e: self._set(down=True)), ("<ButtonRelease-1>", self._release)):
            self.bind(ev, fn)
        self.bind("<Configure>", lambda e: self._draw())

    def _set(self, **kw):
        for k, v in kw.items():
            setattr(self, k, v)
        self._draw()

    def _release(self, e):
        fire = self.down and self.enabled and 0 <= e.x <= self.winfo_width() and 0 <= e.y <= self.winfo_height()
        self._set(down=False)
        if fire:
            self.command()

    def rescale(self, s):
        self.h = max(28, round(self.base_h * s))
        self.configure(width=round(self.base_w * s), height=self.h)
        self._draw()

    def set_enabled(self, on, text=None):
        self.enabled = on
        if text:
            self.text = text
        self.configure(cursor="hand2" if on else "arrow")
        self._draw()

    def _draw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.h
        if self.primary:
            bg = C["blue_hi"] if (self.down or self.hover) and self.enabled else C["blue"]
            fg = "#FFFFFF"
            if not self.enabled:
                bg, fg = "#B8D6FF", "#FFFFFF"
        else:
            bg = "#DCDCE1" if (self.down or self.hover) and self.enabled else C["fill"]
            fg = C["blue"] if self.enabled else C["text2"]
        round_rect(self, 0, 0, w - 1, h - 1, h / 2, fill=bg, outline="")
        self.create_text(w / 2, h / 2, text=self.text, fill=fg, font=self.font)


class StatusPill(tk.Canvas):
    def __init__(self, master, font):
        super().__init__(master, bg=master["bg"], highlightthickness=0, bd=0, height=32)
        self.font = font
        self.set("idle", "Connecting…")

    def redraw(self):
        self.set(*self._last)

    def set(self, state, text):
        self._last = (state, text)
        if len(text) > 70:
            text = text[:69] + "…"
        tint, fg = TINT[state]
        h = self.font.metrics("linespace") + 14
        w = self.font.measure(text) + h + 18
        self.configure(width=w, height=h)
        self.delete("all")
        round_rect(self, 0, 0, w - 1, h - 1, h / 2, fill=tint, outline="")
        r, cy = 5, h / 2
        self.create_oval(h / 2 - r, cy - r, h / 2 + r, cy + r, fill=DOT[state], outline="")
        self.create_text(h / 2 + 10, cy, text=text, anchor="w", fill=fg, font=self.font)


class SensorCard(Card):
    def __init__(self, master, name, subtitle, fonts):
        super().__init__(master, radius=20, pad=20)
        b = self.body
        top = tk.Frame(b, bg=C["card"])
        top.pack(fill="x")
        tk.Label(top, text=name, font=fonts["title"], bg=C["card"], fg=C["text"]).pack(side="left")
        self.badge = tk.Label(top, text="", font=fonts["small_b"], bg=C["card"], fg=C["text2"])
        self.badge.pack(side="right")
        self.dot = tk.Canvas(top, width=10, height=10, bg=C["card"], highlightthickness=0)
        self.dot.pack(side="right", padx=(0, 6))
        self._dot = self.dot.create_oval(1, 1, 9, 9, fill=C["text2"], outline="")
        self.subtitle = subtitle
        self.sub = tk.Label(b, text=subtitle, font=fonts["small"], bg=C["card"], fg=C["text2"], anchor="w")
        self.sub.pack(fill="x", pady=(2, 0))
        self.sep = tk.Frame(b, bg=C["sep"], height=1)
        self.sep.pack(fill="x", pady=(14, 4))
        self.rows = []

        self.vals = {}
        for n, (key, label, unit, _f) in enumerate(METRICS):
            if n:
                tk.Frame(b, bg=C["sep"], height=1).pack(fill="x", padx=(18, 0))
            row = tk.Frame(b, bg=C["card"])
            row.pack(fill="x", pady=(6, 6) if n < 2 else (6, 0))
            self.rows.append(row)
            d = tk.Canvas(row, width=10, height=10, bg=C["card"], highlightthickness=0)
            d.create_oval(0, 0, 9, 9, fill=C[key], outline="")
            d.pack(side="left", padx=(0, 8))
            tk.Label(row, text=label, font=fonts["label"], bg=C["card"], fg=C["text"]).pack(side="left")
            tk.Label(row, text=unit, font=fonts["unit"], bg=C["card"], fg=C["text2"], width=6,
                     anchor="w").pack(side="right", padx=(4, 0))
            v = tk.Label(row, text="–", font=fonts["value"], bg=C["card"], fg=C["text"])
            v.pack(side="right")
            self.vals[key] = v

    def rescale(self, s):
        self.set_pad(max(10, round(20 * s)))
        self.sep.pack_configure(pady=(round(14 * s), round(4 * s)))
        p = max(2, round(6 * s))
        for n, row in enumerate(self.rows):
            row.pack_configure(pady=(p, p) if n < 2 else (p, 0))

    def update_reading(self, r):
        err = r.get("error")
        for key, _l, _u, fmt in METRICS:
            v = r.get(key)
            try:
                txt = "–" if v is None else fmt.format(v)
            except (TypeError, ValueError):
                txt = str(v)
            self.vals[key].configure(text=txt, fg=C["text2"] if err or v is None else C["text"])
        if err:
            state, badge = "warn", "Check"
            note = err if len(err) <= 44 else err[:43] + "…"
        elif all(r.get(k) is None for k, *_ in METRICS):
            state, badge, note = "idle", "No data", "no values received"
        else:
            state, badge, note = "ok", "Live", ""
        self.dot.itemconfigure(self._dot, fill=DOT[state])
        self.badge.configure(text=badge, fg=TINT[state][1])
        self.sub.configure(text=self.subtitle + (f"  ·  {note}" if note else ""),
                           fg=TINT["warn"][1] if err else C["text2"])

    def set_waiting(self):
        self.dot.itemconfigure(self._dot, fill=DOT["idle"])
        self.badge.configure(text="Waiting", fg=TINT["idle"][1])
        self.sub.configure(text=self.subtitle, fg=C["text2"])
        for v in self.vals.values():
            v.configure(fg=C["text2"])


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Rizobox")
        self.cfg = load_config(CONFIG_PATH)
        self.logger = Logger(self.cfg)
        self.client = None
        self.last = None
        self.q = queue.Queue()
        self.busy_read = False
        self.next_auto = None
        self.last_auto_sync = None
        self.receiver = None
        if self.cfg["connection"].get("mode") == "host_push":
            hist = self.logger.append_history if self.cfg.get("save_host_history", True) else None
            raw = os.path.join(self.logger.data_dir, "..", "raw_frames.log") if self.cfg.get("log_raw_frames") else None
            self.receiver = HostReceiver(int(self.cfg["connection"].get("listen_port", 2404)),
                                         on_history=hist, raw_log=raw)
            self.receiver.start()

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(200, self.poll)
        self.after(200, self.drain)
        mins = float(self.cfg.get("auto_save_minutes", 0) or 0)
        if mins > 0:
            self.next_auto = dt.datetime.now() + dt.timedelta(minutes=mins)
            self.after(1000, self.auto_tick)

    # ---------- UI ----------
    def _build_ui(self):
        fam = pick_font(self)
        # base sizes at a 1240x800 window; everything scales with the window (see _rescale)
        self.font_base = {
            "large": (28, "bold"), "sub": (12, "normal"), "title": (16, "bold"),
            "value": (20, "bold"), "unit": (12, "normal"), "label": (13, "normal"),
            "small": (11, "normal"), "small_b": (11, "bold"), "btn": (13, "bold"),
            "pill": (11, "bold"),
        }
        self.fonts = f = {k: tkfont.Font(self, family=fam, size=sz, weight=wt)
                          for k, (sz, wt) in self.font_base.items()}
        self._scale = 1.0
        self.configure(bg=C["bg"])
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = min(1240, sw), min(800, sh - 40)
        self.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 3)}")
        self.minsize(640, 480)
        if sh < 700:  # small touchscreen: use the whole screen (Esc leaves fullscreen)
            self.attributes("-fullscreen", True)
        self.bind("<F11>", lambda e: self.attributes("-fullscreen", not self.attributes("-fullscreen")))
        self.bind("<Escape>", lambda e: self.attributes("-fullscreen", False))
        self.bind("<Configure>", self._on_resize)
        self._resize_job = None

        self.root_frame = root = tk.Frame(self, bg=C["bg"])
        root.pack(fill="both", expand=True, padx=28, pady=(20, 18))

        # header: large title + live status
        hdr = tk.Frame(root, bg=C["bg"])
        hdr.pack(fill="x")
        left = tk.Frame(hdr, bg=C["bg"])
        left.pack(side="left")
        tk.Label(left, text="Soil Sensors", font=f["large"], bg=C["bg"], fg=C["text"]).pack(anchor="w")
        tk.Label(left, text=f"Rizobox  ·  {len(self.cfg['sensors'])} probes  ·  "
                            f"{dt.date.today():%A, %d %B}", font=f["sub"], bg=C["bg"], fg=C["text2"]).pack(anchor="w")
        self.pill = StatusPill(hdr, f["pill"])
        self.pill.pack(side="right", anchor="n", pady=(10, 0))

        # bottom bar: save info + actions
        self.bar = bar = Card(root, radius=18, pad=14)
        bar.pack(side="bottom", fill="x")
        bb = bar.body
        txt = tk.Frame(bb, bg=C["card"])
        txt.pack(side="left", fill="x", expand=True, padx=(6, 0))
        self.info_lbl = tk.Label(txt, text="Nothing saved yet", font=f["small_b"], bg=C["card"],
                                 fg=C["text"], anchor="w")
        self.info_lbl.pack(fill="x")
        self.next_lbl = tk.Label(txt, text=self._data_hint(), font=f["small"], bg=C["card"],
                                 fg=C["text2"], anchor="w")
        self.next_lbl.pack(fill="x")
        self.btn = PillButton(bb, "Save & Sync", self.save_and_sync, f["btn"], primary=True, width=170)
        self.btn.pack(side="right")
        self.btn2 = PillButton(bb, "Open Folder", self.open_folder, f["btn"], primary=False, width=150)
        self.btn2.pack(side="right", padx=10)

        # sensor cards
        self.grid_frame = tk.Frame(root, bg=C["bg"])
        self.grid_frame.pack(fill="both", expand=True, pady=(14, 10))
        self.cards = []
        for i, s in enumerate(self.cfg["sensors"], 1):
            sub = "Soil probe"
            chans = sorted({m.get("channel") for m in (s.get("temp"), s.get("hum"), s.get("ec"))
                            if isinstance(m, dict) and isinstance(m.get("channel"), int)})
            if chans:
                sub = "Channel " + " & ".join(str(c) for c in chans)
            elif isinstance(s.get("channel"), int):
                sub = f"Channel {s['channel']}"
            self.cards.append(SensorCard(self.grid_frame, s.get("name", f"Sensor {i}"), sub, f))
        self._cols = None
        self.grid_frame.bind("<Configure>", self._layout)

    def _on_resize(self, e):
        if e.widget is self:
            if self._resize_job:
                self.after_cancel(self._resize_job)
            self._resize_job = self.after(60, self._rescale)

    def _rescale(self):
        self._resize_job = None
        w, h = self.winfo_width(), self.winfo_height()
        s = max(0.5, min(1.35, w / 1240, h / 800))
        if abs(s - self._scale) < 0.03:
            return
        self._scale = s
        for k, (sz, _wt) in self.font_base.items():
            self.fonts[k].configure(size=max(7, round(sz * s)))
        for b in (self.btn, self.btn2):
            b.rescale(s)
        self.pill.redraw()
        self.root_frame.pack_configure(padx=round(28 * s), pady=(round(20 * s), round(18 * s)))
        self.grid_frame.pack_configure(pady=(round(14 * s), round(10 * s)))
        self.bar.set_pad(max(8, round(14 * s)))
        for c in self.cards:
            c.rescale(s)
        self._cols = None
        self._layout(type("E", (), {"width": self.grid_frame.winfo_width()}))

    def _data_hint(self):
        mins = float(self.cfg.get("auto_save_minutes", 0) or 0)
        where = os.path.relpath(self.logger.data_dir, APP_DIR)
        return f"Auto-saves every {mins:g} min to {where}" if mins > 0 else f"Data folder: {where}"

    def _layout(self, e):
        cols = 3 if e.width >= 720 else 2 if e.width >= 480 else 1
        if cols == self._cols:
            return
        self._cols = cols
        g = self.grid_frame
        for c in range(3):
            g.columnconfigure(c, weight=1 if c < cols else 0, uniform="c" if c < cols else "")
        for k, card in enumerate(self.cards):
            g8 = max(4, round(8 * self._scale))
            card.grid(row=k // cols, column=k % cols, sticky="new", padx=g8, pady=g8)

    def set_info(self, text, state="ok"):
        color = {"ok": C["text"], "warn": TINT["warn"][1], "err": TINT["err"][1]}[state]
        self.info_lbl.configure(text=text, fg=color)

    # ---------- reading ----------
    def poll(self):
        if not self.busy_read:
            self.busy_read = True
            threading.Thread(target=self._read_worker, daemon=True).start()
        self.after(int(float(self.cfg.get("poll_interval_s", 5)) * 1000), self.poll)

    def _read_worker(self):
        if self.receiver:
            try:
                latest, t = self.receiver.snapshot()
                if self.receiver.error:
                    raise IOError(self.receiver.error)
                if not latest:
                    state = "host connected, waiting for its first reading" if self.receiver.connected \
                        else "waiting for the host to connect (Pi must be 192.168.0.30)"
                    raise IOError(state)
                rows = readings_from_channels(self.cfg, latest)
                age = (dt.datetime.now() - t).total_seconds()
                if age > float(self.cfg.get("stale_after_s", 600)):
                    for r in rows:
                        r["error"] = f"no new data from host for {int(age // 60)} min"
                self.q.put(("data", rows))
            except Exception as e:  # noqa: BLE001
                self.q.put(("readerr", str(e)))
            finally:
                self.busy_read = False
            return
        try:
            if self.client is None:
                self.client = make_client(self.cfg["connection"])
            if not self.client.connected and not self.client.connect():
                raise IOError("cannot open " + str(self.cfg["connection"].get("port") or self.cfg["connection"].get("tcp_host")))
            self.q.put(("data", read_all_sensors(self.client, self.cfg)))
        except Exception as e:  # noqa: BLE001
            try:
                if self.client:
                    self.client.close()
            except Exception:
                pass
            self.client = None
            self.q.put(("readerr", str(e)))
        finally:
            self.busy_read = False

    def drain(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "data":
                    self.last = (dt.datetime.now(), payload)
                    errs = set()
                    for card, r in zip(self.cards, payload):
                        card.update_reading(r)
                        if r["error"]:
                            errs.add(r["error"])
                    t = self.last[0].strftime("%H:%M:%S")
                    if errs:
                        what = f"{len(errs)} issues" if len(errs) > 1 else next(iter(errs))
                        self.pill.set("warn", f"Updated {t}  ·  {what}")
                    else:
                        self.pill.set("ok", f"Live  ·  Updated {t}")
                elif kind == "readerr":
                    msg = payload[:1].upper() + payload[1:]
                    self.pill.set("idle" if "waiting" in payload else "err", msg)
                    for card in self.cards:
                        card.set_waiting()
                elif kind == "sync":
                    ok, msg = payload
                    self.set_info(f"{msg}  ·  {dt.datetime.now():%H:%M}", "ok" if ok else "err")
                    self.btn.set_enabled(True, "Save & Sync")
        except queue.Empty:
            pass
        self.after(200, self.drain)

    # ---------- save / sync ----------
    def save(self):
        if not self.last or all(r["temp"] is None for r in self.last[1]):
            return None
        return self.logger.append(self.last[1], self.last[0])

    def save_and_sync(self):
        path = self.save()
        if path is None:
            self.set_info("No valid reading yet, nothing saved", "warn")
            return
        self.set_info(f"Saved to {os.path.basename(path)}  ·  Syncing…")
        self.btn.set_enabled(False, "Syncing…")
        threading.Thread(target=lambda: self.q.put(("sync", run_sync(self.cfg))), daemon=True).start()

    def auto_tick(self):
        if self.next_auto and dt.datetime.now() >= self.next_auto:
            mins = float(self.cfg.get("auto_save_minutes", 0))
            self.next_auto = dt.datetime.now() + dt.timedelta(minutes=mins)
            path = self.save()
            if path:
                now = dt.datetime.now()
                every = float(self.cfg.get("sync", {}).get("auto_sync_minutes", 60))
                if self.last_auto_sync is None or (now - self.last_auto_sync).total_seconds() >= every * 60 - 5:
                    self.last_auto_sync = now
                    self.set_info(f"Auto-saved to {os.path.basename(path)} at {now:%H:%M}  ·  Syncing…")
                    threading.Thread(target=lambda: self.q.put(("sync", run_sync(self.cfg))), daemon=True).start()
                else:
                    self.set_info(f"Auto-saved to {os.path.basename(path)} at {now:%H:%M}")
        if self.next_auto:
            left = max(0, int((self.next_auto - dt.datetime.now()).total_seconds()))
            self.next_lbl.configure(text=f"Next auto-save in {left // 60}:{left % 60:02d}  ·  "
                                         f"{os.path.relpath(self.logger.data_dir, APP_DIR)}")
        self.after(1000, self.auto_tick)

    def open_folder(self):
        subprocess.Popen(["xdg-open", self.logger.data_dir])

    def on_close(self):
        try:
            if self.client:
                self.client.close()
        finally:
            self.destroy()


if __name__ == "__main__":
    try:
        app = App()
    except tk.TclError as e:
        sys.exit(f"Cannot open the window ({e}).\n"
                 "Start the app from the Pi's desktop icon, or run 'bash run.sh', which uses the Pi's "
                 "screen (DISPLAY=:0) when started over SSH. The Pi must be logged in to its desktop.")
    app.mainloop()
