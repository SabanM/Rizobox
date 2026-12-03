#!/usr/bin/env python3
"""Rizobox soil sensor logger: live view of 6 sensors, daily CSV, OneDrive sync via rclone."""
import csv
import datetime as dt
import os
import queue
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import ttk, messagebox

from modbus_io import load_config, make_client, read_all_sensors, DEFAULT_CONFIG
from host_push import HostReceiver, readings_from_channels

CONFIG_PATH = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_CONFIG


class Logger:
    def __init__(self, cfg):
        self.cfg = cfg
        self.data_dir = os.path.expanduser(cfg.get("data_dir", "~/Desktop/sensors/data"))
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


def run_sync(cfg):
    """Run rclone to push ~/Desktop/sensors to OneDrive. Returns (ok, message)."""
    sync = cfg.get("sync", {})
    if not sync.get("enabled", True):
        return False, "Sync disabled in config.json"
    if not shutil.which("rclone"):
        return False, "rclone is not installed (see README)"
    local = os.path.expanduser(sync.get("local_dir", "~/Desktop/sensors"))
    cmd = ["rclone"] + list(sync.get("rclone_args", ["copy", "--update"])) + [local, sync["remote"]]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return False, "rclone timed out"
    if p.returncode == 0:
        return True, "Synced to OneDrive"
    return False, (p.stderr.strip().splitlines() or ["rclone failed"])[-1]


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Rizobox soil sensors")
        self.cfg = load_config(CONFIG_PATH)
        self.logger = Logger(self.cfg)
        self.client = None
        self.last = None
        self.q = queue.Queue()
        self.busy_read = False
        self.next_auto = None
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
        style = ttk.Style(self)
        style.configure("Big.TLabel", font=("DejaVu Sans", 16))
        style.configure("Head.TLabel", font=("DejaVu Sans", 13, "bold"))
        style.configure("Big.TButton", font=("DejaVu Sans", 14, "bold"), padding=10)

        frm = ttk.Frame(self, padding=14)
        frm.pack(fill="both", expand=True)

        heads = ["Sensor", "Temp (°C)", "Humidity (%)", "EC (µS/cm)"]
        for c, h in enumerate(heads):
            ttk.Label(frm, text=h, style="Head.TLabel").grid(row=0, column=c, padx=14, pady=(0, 8), sticky="w")

        self.cells = []
        for i, s in enumerate(self.cfg["sensors"], 1):
            label = s.get("name", f"Sensor {i}")
            if isinstance(s.get("channel"), int):
                label += f"  (ch {s['channel']})"
            ttk.Label(frm, text=label, style="Big.TLabel").grid(row=i, column=0, padx=14, pady=4, sticky="w")
            row = []
            for c in range(1, 4):
                v = tk.StringVar(value="--")
                ttk.Label(frm, textvariable=v, style="Big.TLabel", width=9).grid(row=i, column=c, padx=14, pady=4, sticky="w")
                row.append(v)
            self.cells.append(row)

        bar = ttk.Frame(frm)
        bar.grid(row=len(self.cells) + 1, column=0, columnspan=4, pady=(16, 4), sticky="ew")
        self.btn = ttk.Button(bar, text="Save & Sync", style="Big.TButton", command=self.save_and_sync)
        self.btn.pack(side="left")
        ttk.Button(bar, text="Open data folder", command=self.open_folder).pack(side="left", padx=10)

        self.status = tk.StringVar(value="Connecting…")
        self.info = tk.StringVar(value="")
        ttk.Label(frm, textvariable=self.status, foreground="#444").grid(row=len(self.cells) + 2, column=0, columnspan=4, sticky="w")
        ttk.Label(frm, textvariable=self.info, foreground="#444").grid(row=len(self.cells) + 3, column=0, columnspan=4, sticky="w")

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
                    for row, r in zip(self.cells, payload):
                        for var, k in zip(row, ("temp", "hum", "ec")):
                            var.set("--" if r[k] is None else f"{r[k]:g}")
                        if r["error"]:
                            errs.add(r["error"])
                    t = self.last[0].strftime("%H:%M:%S")
                    self.status.set(f"Last read {t}" + (f"   ⚠ {'; '.join(errs)}" if errs else ""))
                elif kind == "readerr":
                    self.status.set(f"⚠ {payload}")
                elif kind == "sync":
                    ok, msg = payload
                    self.info.set(("✔ " if ok else "⚠ ") + msg + "   " + dt.datetime.now().strftime("%H:%M:%S"))
                    self.btn.state(["!disabled"])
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
            messagebox.showwarning("No data", "No valid reading yet, nothing saved.")
            return
        self.info.set(f"Saved to {path}. Syncing…")
        self.btn.state(["disabled"])
        threading.Thread(target=lambda: self.q.put(("sync", run_sync(self.cfg))), daemon=True).start()

    def auto_tick(self):
        if self.next_auto and dt.datetime.now() >= self.next_auto:
            mins = float(self.cfg.get("auto_save_minutes", 0))
            self.next_auto = dt.datetime.now() + dt.timedelta(minutes=mins)
            path = self.save()
            if path:
                self.info.set(f"Auto-saved to {os.path.basename(path)} at {dt.datetime.now():%H:%M}. Syncing…")
                threading.Thread(target=lambda: self.q.put(("sync", run_sync(self.cfg))), daemon=True).start()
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
