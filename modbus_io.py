"""Shared Modbus helpers for the Rizobox logger (works with pymodbus 3.x)."""
import inspect
import time
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
# config.json is your local copy (not in git); config.default.json is the shipped default
DEFAULT_CONFIG = os.path.join(HERE, "config.json")
if not os.path.exists(DEFAULT_CONFIG):
    DEFAULT_CONFIG = os.path.join(HERE, "config.default.json")


def load_config(path=DEFAULT_CONFIG):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def make_client(conn):
    """Build a pymodbus client from the 'connection' block of config.json."""
    if conn.get("mode", "rtu").lower() == "tcp":
        from pymodbus.client import ModbusTcpClient
        return ModbusTcpClient(conn["tcp_host"], port=int(conn.get("tcp_port", 502)),
                               timeout=float(conn.get("timeout_s", 1.0)))
    from pymodbus.client import ModbusSerialClient
    kwargs = dict(port=conn["port"], baudrate=int(conn.get("baudrate", 9600)),
                  parity=conn.get("parity", "N"), stopbits=int(conn.get("stopbits", 1)),
                  bytesize=int(conn.get("bytesize", 8)), timeout=float(conn.get("timeout_s", 1.0)))
    # pymodbus < 3.7 needed method="rtu"
    if "method" in inspect.signature(ModbusSerialClient.__init__).parameters:
        kwargs["method"] = "rtu"
    return ModbusSerialClient(**kwargs)


def _unit_kw(func):
    """pymodbus renamed the unit argument: unit -> slave (3.0) -> device_id (3.10)."""
    params = inspect.signature(func).parameters
    for name in ("device_id", "slave", "unit"):
        if name in params:
            return name
    return "slave"


def read_registers(client, address, count, unit, function="holding"):
    """Return a list of raw 16-bit registers, or raise IOError."""
    func = client.read_input_registers if function == "input" else client.read_holding_registers
    rr = func(address, count=count, **{_unit_kw(func): unit})
    if rr is None or rr.isError():
        raise IOError(f"Modbus error at reg {address} (unit {unit}): {rr}")
    return list(rr.registers)


def to_value(raw, spec):
    if spec.get("signed") and raw >= 0x8000:
        raw -= 0x10000
    return round(raw * float(spec.get("scale", 1.0)), 3)


def read_all_sensors(client, cfg):
    """Read every sensor in cfg. Returns list of dicts {name, temp, hum, ec, error}.

    Registers for the same unit are fetched in one block read when possible, so
    6 sensors through the host is usually a single request.
    """
    conn = cfg["connection"]
    function = conn.get("function", "holding")
    default_unit = int(conn.get("slave_id", 1))

    # group the wanted registers by unit
    wanted = {}
    for s in cfg["sensors"]:
        unit = int(s.get("slave_id", default_unit))
        for key in ("temp", "hum", "ec"):
            if key in s and s[key] is not None:
                wanted.setdefault(unit, set()).add(int(s[key]["register"]))

    cache, errors = {}, {}
    for unit, regs in wanted.items():
        lo, hi = min(regs), max(regs)
        # retry: when the Pi shares the RS-485 bus with the host, an occasional
        # collision with the host's own polling is normal
        for attempt in range(3):
            try:
                if hi - lo < 100:
                    block = read_registers(client, lo, hi - lo + 1, unit, function)
                    for r in regs:
                        cache[(unit, r)] = block[r - lo]
                else:
                    for r in regs:
                        cache[(unit, r)] = read_registers(client, r, 1, unit, function)[0]
                errors.pop(unit, None)
                break
            except Exception as e:  # noqa: BLE001
                errors[unit] = str(e)
                time.sleep(0.15)

    out = []
    for s in cfg["sensors"]:
        unit = int(s.get("slave_id", default_unit))
        row = {"name": s.get("name", "?"), "temp": None, "hum": None, "ec": None,
               "error": errors.get(unit)}
        for key in ("temp", "hum", "ec"):
            spec = s.get(key)
            if spec and (unit, int(spec["register"])) in cache:
                row[key] = to_value(cache[(unit, int(spec["register"]))], spec)
        out.append(row)
    return out
