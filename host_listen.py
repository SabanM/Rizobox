#!/usr/bin/env python3
"""Accept the monitor host's TCP connection (it connects to this Pi on port 2404)
and print everything it sends, so we can identify its data format.

Usage:  python3 host_listen.py            # listen 90 s, passive, then try a few probes
        python3 host_listen.py --reply --seconds 100   # answer the host's frames with test acks
        python3 host_listen.py --seconds 300 --no-probe
Output is also saved to host_capture.log next to this script.
"""
import argparse
import datetime as dt
import os
import socket
import struct
import time

LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "host_capture.log")


def crc16(data):
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return struct.pack("<H", crc)


def rtu_read(unit, reg, count, fn=3):
    pdu = struct.pack(">BBHH", unit, fn, reg, count)
    return pdu + crc16(pdu)


def tcp_read(unit, reg, count, fn=3, tid=1):
    return struct.pack(">HHHBBHH", tid, 0, 6, unit, fn, reg, count)


PROBES = [
    ("Modbus RTU read unit 1, regs 0-15", rtu_read(1, 0, 16)),
    ("Modbus TCP read unit 1, regs 0-15", tcp_read(1, 0, 16)),
    ("IEC-104 STARTDT act", bytes([0x68, 0x04, 0x07, 0x00, 0x00, 0x00])),
    ("Modbus RTU read unit 2, regs 0-15", rtu_read(2, 0, 16)),
]


def frame645(addr, ctrl, data):
    body = bytes([0x68]) + addr + bytes([0x68, ctrl, len(data)]) + data
    return body + bytes([sum(body) & 0xFF, 0x16])


def ack_variants(fr):
    """Candidate replies to a host frame 68 A0..A5 68 C L DATA CS 16."""
    addr, ctrl, data = fr[1:7], fr[8], fr[10:10 + fr[9]]
    return [
        ("echo same frame", fr),
        ("same data, control 0x20", frame645(addr, 0x20, data)),
        ("same data, control 0x00", frame645(addr, 0x00, data)),
        ("empty, control 0x20", frame645(addr, 0x20, b"")),
        ("same data, control 0x80", frame645(addr, 0x80, data)),
        ("first 2 data bytes, control 0x20", frame645(addr, 0x20, data[:2])),
    ]


def out(f, msg):
    line = f"{dt.datetime.now():%H:%M:%S.%f}"[:-3] + "  " + msg
    print(line, flush=True)
    f.write(line + "\n")
    f.flush()


def show(f, tag, data):
    hx = data.hex(" ")
    asc = "".join(chr(b) if 32 <= b < 127 else "." for b in data)
    out(f, f"{tag} {len(data)} bytes\n    HEX: {hx}\n    TXT: {asc}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=2404)
    ap.add_argument("--seconds", type=int, default=90)
    ap.add_argument("--no-probe", action="store_true")
    ap.add_argument("--reply", action="store_true",
                    help="answer the host's 68..16 frames with candidate acknowledgements")
    a = ap.parse_args()

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind(("0.0.0.0", a.port))
    except OSError:
        raise SystemExit(f"Port {a.port} is already used by another program, probably an earlier "
                         f"host_listen.py still running. See it with:  sudo ss -ltnp | grep {a.port}\n"
                         f"Stop it with:  pkill -f host_listen.py   then run this again.")
    srv.listen(5)
    srv.settimeout(30)
    with open(LOG, "a", encoding="utf-8") as f:
        out(f, f"Listening on port {a.port} ... (waiting up to 30 s for the host)")
        try:
            conn, addr = srv.accept()
        except socket.timeout:
            out(f, "No connection. Check that the Pi has address 192.168.0.30 (ip addr) and the cable.")
            return
        out(f, f"Host connected from {addr[0]}:{addr[1]}")
        conn.settimeout(1.0)
        start = time.time()
        last_rx = time.time()
        probes = [] if (a.no_probe or a.reply) else list(PROBES)
        while time.time() - start < a.seconds:
            try:
                data = conn.recv(4096)
                if not data:
                    out(f, "Host closed the connection.")
                    break
                show(f, "RECEIVED", data)
                last_rx = time.time()
                if a.reply and len(data) >= 12 and data[0] == 0x68 and data[7] == 0x68:
                    variants = ack_variants(data[:12 + data[9]])
                    idx = int((time.time() - start) // 15) % len(variants)
                    name, frame = variants[idx]
                    out(f, f"Replying with: {name}")
                    show(f, "SENT", frame)
                    conn.sendall(frame)
            except socket.timeout:
                pass
            # if the host stays quiet for 15 s, it may be waiting to be asked: try a probe
            if probes and time.time() - last_rx > 15:
                name, frame = probes.pop(0)
                out(f, f"Host quiet, sending probe: {name}")
                show(f, "SENT", frame)
                try:
                    conn.sendall(frame)
                except OSError as e:
                    out(f, f"send failed: {e}")
                    break
                last_rx = time.time()
        conn.close()
        out(f, f"Done. Log saved to {LOG}")


if __name__ == "__main__":
    main()
