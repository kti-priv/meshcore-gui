#!/usr/bin/env python3
"""
Smoke test: confirm the official `meshcore` Python library talks to the
T096 companion over BLE (via the XIAO nRF54L15 HCI adapter).

Run:  python meshcore_py_smoke.py [--addr MAC] [--pin 123456]
      (any Python 3.12 with the meshcore deps, e.g. the pipx venv python)
"""

import argparse
import asyncio
import json
import sys

from meshcore import BLEConnection, EventType, MeshCore


def show(label, ev):
    if ev is None:
        print(f"[smoke] {label}: <no reply / timeout>", flush=True)
        return
    if ev.type == EventType.ERROR:
        print(f"[smoke] {label}: ERROR payload={ev.payload!r}", flush=True)
        return
    payload = ev.payload
    if isinstance(payload, (dict, list)):
        text = json.dumps(payload, ensure_ascii=False, default=str)
    else:
        text = repr(payload)
    print(f"[smoke] {label} ({ev.type.name}): {text}", flush=True)


async def run(addr, pin):
    cx = BLEConnection(address=addr, pin=pin)
    mc = MeshCore(cx, debug=False, only_error=True)

    print("[smoke] connecting (BLE) ...", flush=True)
    res = await mc.connect()
    if res is None:
        print("[smoke] FAILED to connect", flush=True)
        return 1
    print(f"[smoke] connected, appstart -> {res.type.name}", flush=True)

    # Device info (firmware version, limits, etc.)
    show("device_info", await mc.commands.send_device_query())

    # Battery + storage
    show("battery", await mc.commands.get_bat())

    # Device time
    show("device_time", await mc.commands.get_time())

    # Channels 0..2 (device reports up to 40 slots, but usually few populated)
    for i in range(3):
        show(f"channel[{i}]", await mc.commands.get_channel(i))

    # Contacts
    show("contacts", await mc.commands.get_contacts())

    await mc.disconnect()
    print("[smoke] OK", flush=True)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--addr", default="AA:BB:CC:DD:EE:FF",
                    help="BLE MAC of your companion node")
    ap.add_argument("--pin", default="123456")
    args = ap.parse_args()
    try:
        sys.exit(asyncio.run(run(args.addr, args.pin)))
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        sys.exit(130)
