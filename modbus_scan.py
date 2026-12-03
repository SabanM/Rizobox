#!/usr/bin/env python3
"""Dump raw registers from the host so you can match them to the values on its screen.

Usage:
    python3 modbus_scan.py                 # registers 0..63 of the slave in config.json
    python3 modbus_scan.py --start 0 --count 120 --function input
    python3 modbus_scan.py --find-slave    # try slave ids 1..20 at the configured baud
    python3 modbus_scan.py --find-baud     # try common baud rates with the configured slave id
"""
import argparse
import sys

from modbus_io import load_config, make_client, read_registers, DEFAULT_CONFIG


def signed(v):
    return v - 0x10000 if v >= 0x8000 else v


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--count", type=int, default=64)
    ap.add_argument("--slave", type=int)
    ap.add_argument("--function", choices=["holding", "input"])
    ap.add_argument("--find-slave", action="store_true")
    ap.add_argument("--find-baud", action="store_true")
    a = ap.parse_args()

    cfg = load_config(a.config)
    conn = cfg["connection"]
    unit = a.slave or int(conn.get("slave_id", 1))
    function = a.function or conn.get("function", "holding")

    if a.find_baud:
        for baud in (9600, 4800, 19200, 38400, 115200, 2400):
            conn["baudrate"] = baud
            c = make_client(conn)
            c.connect()
            try:
                read_registers(c, 0, 1, unit, function)
                print(f"Answer at {baud} baud, slave {unit}")
            except Exception:
                print(f"  no answer at {baud}")
            c.close()
        return

    client = make_client(conn)
    if not client.connect():
        sys.exit(f"Could not open connection: {conn}")

    if a.find_slave:
        for u in range(1, 21):
            try:
                read_registers(client, 0, 1, u, function)
                print(f"Slave {u} answers")
            except Exception:
                pass
        client.close()
        return

    print(f"Reading {function} registers {a.start}..{a.start + a.count - 1} from slave {unit}")
    print(f"{'reg':>5} {'hex':>6} {'raw':>7} {'signed':>7} {'x0.1':>8} {'x0.01':>8}")
    chunk = 32
    for base in range(a.start, a.start + a.count, chunk):
        n = min(chunk, a.start + a.count - base)
        try:
            regs = read_registers(client, base, n, unit, function)
        except Exception as e:
            print(f"{base:>5}  error: {e}")
            continue
        for i, v in enumerate(regs):
            if v == 0:
                continue
            print(f"{base + i:>5} {base + i:#06x} {v:>7} {signed(v):>7} {signed(v) / 10:>8.1f} {signed(v) / 100:>8.2f}")
    print("(registers that read 0 are hidden)")
    client.close()


if __name__ == "__main__":
    main()
