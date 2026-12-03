"""Receiver for the RS-XZJ-100 host's own TCP upload protocol.

The host connects as a TCP *client* to its configured server (this Pi) and sends
DL/T 645-style frames:

    68 A0..A5 68 C L DATA[L] CS 16      (every DATA byte is stored +0x33)

Decoded DATA (after subtracting 0x33):
    [0]  frame type: 0x00 login/heartbeat, 0x03 real-time values, 0x09 history records
    [1]  0xEA (constant)
    ...  payload
    [-4:] device id, BCD little-endian (e.g. 40437859)

Real-time (type 3):  records of 5 bytes  ch, v1(int16 LE), v2(uint16 LE)  for ch = 1..12,
                     followed by 16 status bytes.
History (type 9):    [2] = record count, then records of 9 bytes
                     ch, v1(int16 LE), v2(uint16 LE), time(uint32 LE, host clock as unix seconds)

For a temperature/humidity channel v1 = temperature x10 and v2 = humidity x10.
Every frame must be acknowledged by sending it back with control code 0x20,
otherwise the host keeps repeating it.

Decoded by observation (no public spec), see README.
"""
import datetime as dt
import socket
import struct
import threading
import time


def checksum(b):
    return sum(b) & 0xFF


def make_ack(frame):
    body = bytearray(frame[:-2])
    body[8] = 0x20
    return bytes(body) + bytes([checksum(body), 0x16])


def split_frames(buf):
    """Yield complete valid frames from bytearray buf; consumed bytes are removed."""
    frames = []
    while True:
        start = buf.find(0x68)
        if start < 0:
            buf.clear()
            break
        if start:
            del buf[:start]
        if len(buf) < 12:
            break
        if buf[7] != 0x68:
            del buf[0]
            continue
        total = 12 + buf[9]
        if len(buf) < total:
            break
        fr = bytes(buf[:total])
        if fr[-1] == 0x16 and checksum(fr[:-2]) == fr[-2]:
            frames.append(fr)
            del buf[:total]
        else:
            del buf[0]
    return frames


def decode(frame):
    """Return dict: {type, device, records:[(ch, v1, v2, time|None)], raw}."""
    n = frame[9]
    d = bytes((x - 0x33) & 0xFF for x in frame[10:10 + n])
    out = {"type": d[0] if d else None, "records": [], "device": None, "raw": d}
    if len(d) >= 4:
        out["device"] = d[-4:][::-1].hex()
    body = d[:-4]
    if out["type"] == 0x03:
        i, ch = 2, 1
        while i + 5 <= len(body) and body[i] == ch:
            v1, v2 = struct.unpack_from("<hH", body, i + 1)
            out["records"].append((ch, v1, v2, None))
            i += 5
            ch += 1
    elif out["type"] == 0x09 and len(body) > 3:
        count = body[2]
        i = 3
        for _ in range(count):
            if i + 9 > len(body):
                break
            ch = body[i]
            v1, v2, t = struct.unpack_from("<hHI", body, i + 1)
            out["records"].append((ch, v1, v2, t))
            i += 9
    return out


class HostReceiver(threading.Thread):
    """Listens for the host, acknowledges every frame and keeps the latest values.

    latest:   {channel: (v1_raw, v2_raw)}  from the most recent real-time frame
    on_history(list of (datetime_hostclock, ch, v1, v2)) is called for history records.
    """

    def __init__(self, port=2404, on_history=None, log=None, raw_log=None):
        super().__init__(daemon=True)
        self.raw_log = raw_log
        self.port = port
        self.on_history = on_history
        self.log = log or (lambda m: None)
        self.latest = {}
        self.latest_time = None
        self.device = None
        self.connected = False
        self.error = None
        self.lock = threading.Lock()

    def run(self):
        while True:
            try:
                self._serve()
            except Exception as e:  # noqa: BLE001
                self.error = str(e)
                self.log(f"receiver error: {e}")
                time.sleep(5)

    def _serve(self):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", self.port))
        srv.listen(2)
        self.error = None
        self.log(f"waiting for host on port {self.port}")
        while True:
            conn, addr = srv.accept()
            self.log(f"host connected from {addr[0]}")
            self.connected = True
            conn.settimeout(120)
            buf = bytearray()
            try:
                while True:
                    data = conn.recv(4096)
                    if not data:
                        break
                    buf += data
                    for fr in split_frames(buf):
                        conn.sendall(make_ack(fr))
                        self._on_frame(decode(fr))
            except (socket.timeout, OSError) as e:
                self.log(f"host connection ended: {e}")
            finally:
                self.connected = False
                conn.close()

    def _on_frame(self, msg):
        self.device = msg["device"] or self.device
        if self.raw_log and msg["type"] != 0x00:
            try:
                with open(self.raw_log, "a", encoding="utf-8") as f:
                    f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} type={msg['type']} "
                            f"{msg['raw'].hex(' ')}\n")
            except OSError:
                pass
        if msg["type"] == 0x03 and msg["records"]:
            with self.lock:
                self.latest = {ch: (v1, v2) for ch, v1, v2, _ in msg["records"]}
                self.latest_time = dt.datetime.now()
        elif msg["type"] == 0x09 and msg["records"] and self.on_history:
            recs = [(dt.datetime.fromtimestamp(t, dt.timezone.utc).replace(tzinfo=None), ch, v1, v2)
                    for ch, v1, v2, t in msg["records"]]
            self.on_history(recs)

    def snapshot(self):
        with self.lock:
            return dict(self.latest), self.latest_time


def readings_from_channels(cfg, latest):
    """Turn {ch: (v1, v2)} into the app's per-sensor rows using cfg['sensors'] mapping.

    Each value spec: {"channel": n, "field": 1|2, "scale": s, "signed": bool}
    """
    rows = []
    for s in cfg["sensors"]:
        row = {"name": s.get("name", "?"), "temp": None, "hum": None, "ec": None, "error": None}
        for key in ("temp", "hum", "ec"):
            spec = s.get(key)
            if not spec:
                continue
            pair = latest.get(int(spec["channel"]))
            if pair is None:
                continue
            raw = pair[int(spec.get("field", 1)) - 1]
            if not spec.get("signed", key == "temp") and raw < 0:
                raw += 0x10000
            row[key] = round(raw * float(spec.get("scale", 1.0)), 3)
        rows.append(row)
    return rows
