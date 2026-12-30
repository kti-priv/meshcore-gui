#!/usr/bin/env python3
"""Headless RF diagnostic for the MeshCore companion node.

Connects over BLE, snapshots radio/packet/core stats, listens for mesh
traffic for a while, sends one test ping on PING_CHANNEL, waits for replies,
then snapshots stats again so TX/RX counters can be compared.

Usage: meshcore_rf_diag.py [--listen 90] [--reply-wait 60]
       (any Python 3.12 with the meshcore deps, e.g. the pipx venv python)
"""

import argparse
import asyncio
import logging
import time

from meshcore import BLEConnection, EventType, MeshCore

ADDR = "AA:BB:CC:DD:EE:FF"  # placeholder — set to your companion's MAC
PIN = "123456"
PING_CHANNEL = 3  # index of your test-ping channel

logging.basicConfig(level=logging.WARNING)

_events = []


def log(msg):
    print(f"[rf-diag {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def _cb(name):
    def cb(ev):
        payload = ev.payload
        if isinstance(payload, dict):
            payload = {k: v for k, v in payload.items() if k != "text"}
            payload["text_len"] = len(str(ev.payload.get("text", "")))
        _events.append((time.time(), name))
        log(f"EVENT {name}: {payload}")
    return cb


async def snapshot_stats(mc, label):
    snap = {}
    for kind, getter in (
        ("radio", mc.commands.get_stats_radio),
        ("packets", mc.commands.get_stats_packets),
        ("core", mc.commands.get_stats_core),
    ):
        try:
            ev = await getter()
            if ev is not None and ev.type.name.upper().endswith(kind.upper()):
                snap[kind] = dict(ev.payload)
                log(f"{label} {kind}: {snap[kind]}")
            else:
                log(f"{label} {kind}: unexpected {ev.type if ev else None}")
        except Exception as exc:
            log(f"{label} {kind} failed: {exc!r}")
    return snap


def diff_stats(t0, t1):
    log("--- deltas (T1 - T0) ---")
    for kind in ("radio", "packets", "core"):
        a, b = t0.get(kind), t1.get(kind)
        if not a or not b:
            continue
        for key in a:
            if isinstance(a[key], (int, float)) and isinstance(b.get(key), (int, float)):
                delta = b[key] - a[key]
                mark = "  <-- CHANGED" if delta else ""
                log(f"  {kind}.{key}: {a[key]} -> {b[key]} (delta {delta}){mark}")


async def teardown(mc):
    try:
        mc.connection_manager.auto_reconnect = False
    except Exception:
        pass
    client = None
    try:
        client = mc.connection_manager.connection.client
    except Exception as exc:
        log(f"cannot reach BLE client: {exc!r}")
    try:
        await asyncio.wait_for(mc.disconnect(), timeout=5)
        log("graceful disconnect done")
    except Exception as exc:
        log(f"graceful disconnect failed: {exc!r}")
    if client is not None and getattr(client, "is_connected", False):
        try:
            await asyncio.wait_for(client.disconnect(), timeout=3)
            log("forced disconnect done")
        except Exception as exc:
            log(f"forced disconnect failed: {exc!r}")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--addr", default=ADDR)
    ap.add_argument("--pin", default=PIN)
    ap.add_argument("--listen", type=float, default=90.0, help="passive listen seconds")
    ap.add_argument("--reply-wait", type=float, default=60.0, help="post-ping wait seconds")
    ap.add_argument("--channel", type=int, default=PING_CHANNEL)
    args = ap.parse_args()

    cx = BLEConnection(address=args.addr, pin=args.pin)
    mc = MeshCore(cx, only_error=True, auto_reconnect=False)
    log(f"connecting to {args.addr} ...")
    res = await asyncio.wait_for(mc.connect(), timeout=25)
    if res is None or res.type.name == "ERROR":
        log(f"connect failed: {res}")
        return 1
    info = res.payload if isinstance(res.payload, dict) else {}
    log(
        "self: name=? adv_type={} tx_power={} max_tx_power={} pubkey={}".format(
            info.get("adv_type"), info.get("tx_power"),
            info.get("max_tx_power"), str(info.get("public_key", ""))[:12],
        )
    )
    log(f"self_info keys: {sorted(info.keys())}")
    for k in ("freq", "bandwidth", "sf", "cr", "tx_power", "radio_freq",
              "radio_bw", "radio_sf", "radio_cr"):
        if k in info:
            log(f"  {k} = {info[k]}")

    for et in (
        EventType.CHANNEL_MSG_RECV, EventType.CONTACT_MSG_RECV,
        EventType.ADVERTISEMENT, EventType.NEW_CONTACT, EventType.ACK,
        EventType.PATH_UPDATE, EventType.MESSAGES_WAITING,
    ):
        mc.subscribe(et, _cb(et.name))

    t0 = await snapshot_stats(mc, "T0")
    log(f"passive listen for {args.listen:.0f}s ...")
    await asyncio.sleep(args.listen)
    log(f"events during passive listen: {len(_events)}")

    log(f"sending 'Ping' on channel {args.channel} ...")
    ev = await mc.commands.send_chan_msg(args.channel, "Ping")
    log(f"send result: {ev.type.name} {ev.payload if ev else None}")

    log(f"waiting {args.reply_wait:.0f}s for replies ...")
    await asyncio.sleep(args.reply_wait)
    t1 = await snapshot_stats(mc, "T1")
    diff_stats(t0, t1)
    log(f"total events: {len(_events)}")

    await teardown(mc)
    log("done")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("interrupted", flush=True)
        raise SystemExit(130)