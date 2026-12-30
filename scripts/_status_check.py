#!/usr/bin/env python3
"""Throwaway: current stats + repeater contact record + freshest adverts."""
import asyncio
import logging
import time
from datetime import datetime

from meshcore import BLEConnection, EventType, MeshCore

ADDR = "AA:BB:CC:DD:EE:FF"  # placeholder — set to your companion's MAC
PIN = "123456"
PREFIX = "deadbeef"  # pubkey prefix of the repeater you are inspecting


def log(msg):
    print(f"[status {time.strftime('%H:%M:%S')}] {msg}", flush=True)


async def main():
    logging.basicConfig(level=logging.WARNING)
    cx = BLEConnection(address=ADDR, pin=PIN)
    mc = MeshCore(cx, only_error=True, auto_reconnect=False)
    try:
        res = await asyncio.wait_for(mc.connect(), timeout=20)
    except Exception as exc:
        log(f"connect failed/timeout (is the phone app connected?): {exc!r}")
        return 1
    if res is None or res.type.name == "ERROR":
        log(f"connect failed: {res}")
        return 1

    for label, getter, etype in (
        ("radio", mc.commands.get_stats_radio, EventType.STATS_RADIO),
        ("packets", mc.commands.get_stats_packets, EventType.STATS_PACKETS),
        ("core", mc.commands.get_stats_core, EventType.STATS_CORE),
    ):
        try:
            ev = await getter()
            if ev is not None and ev.type == etype:
                log(f"{label}: {dict(ev.payload)}")
        except Exception as exc:
            log(f"{label} failed: {exc!r}")

    ev = await mc.commands.get_contacts(timeout=15)
    p = ev.payload
    contacts = list(p.values()) if isinstance(p, dict) else (p or [])
    now = time.time()
    log(f"contacts: {len(contacts)}")
    for c in contacts:
        if str(c.get("public_key", "")).startswith(PREFIX):
            log("repeater record:")
            for k, v in c.items():
                log(f"  {k} = {v!r}")
    ads = sorted(contacts, key=lambda c: c.get("last_advert") or 0, reverse=True)
    log("freshest last_advert:")
    for c in ads[:5]:
        ts = c.get("last_advert") or 0
        when = datetime.fromtimestamp(ts).strftime("%m-%d %H:%M:%S") if ts else "never"
        log(f"  {(c.get('adv_name') or '?'):<24} {when}  ({(now - ts) / 3600:.1f} h ago)")

    try:
        mc.connection_manager.auto_reconnect = False
    except Exception:
        pass
    client = None
    try:
        client = mc.connection_manager.connection.client
    except Exception:
        pass
    try:
        await asyncio.wait_for(mc.disconnect(), timeout=5)
    except Exception:
        pass
    if client is not None and getattr(client, "is_connected", False):
        try:
            await asyncio.wait_for(client.disconnect(), timeout=3)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("interrupted", flush=True)
        raise SystemExit(130)
