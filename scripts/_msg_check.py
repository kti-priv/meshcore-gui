#!/usr/bin/env python3
"""Throwaway: drain the T-Beam companion's offline message queue and report.

CMD_SYNC_NEXT_MESSAGE (0x0A) pops the shared RAM FIFO (<=16 slots, lost on
reboot), so whatever this prints is what the device was holding.
"""
import asyncio
import logging
import time
from datetime import datetime

from meshcore import BLEConnection, EventType, MeshCore

ADDR = "AA:BB:CC:DD:EE:FF"  # placeholder — set to your companion's MAC
PIN = "123456"

_TXT_TYPE = {0: "plain", 1: "cli-data", 2: "signed", 3: "cli-cmd"}


def log(msg):
    print(f"[msgs {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def fmt_ts(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else "?"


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

    # contacts -> map 12-hex-char pubkey prefix to advert name (DM senders)
    prefix_names = {}
    try:
        ev = await mc.commands.get_contacts(timeout=15)
        p = ev.payload
        contacts = list(p.values()) if isinstance(p, dict) else (p or [])
        for c in contacts:
            pk = str(c.get("public_key", "")).lower()
            if pk:
                prefix_names[pk[:12]] = c.get("adv_name") or "?"
        log(f"contacts loaded: {len(contacts)}")
    except Exception as exc:
        log(f"get_contacts failed (sender names will be raw prefixes): {exc!r}")

    chan_names = {}

    async def channel_name(idx):
        if idx not in chan_names:
            name = f"channel {idx}"
            try:
                ev = await asyncio.wait_for(mc.commands.get_channel(idx), timeout=5)
                if ev is not None and ev.payload:
                    name = ev.payload.get("channel_name") or name
            except Exception:
                pass
            chan_names[idx] = name
        return chan_names[idx]

    found = 0
    for i in range(20):  # queue holds at most 16 frames
        try:
            ev = await mc.commands.get_msg(timeout=6)
        except Exception as exc:
            log(f"get_msg failed: {exc!r}")
            break
        if ev is None:
            log("get_msg: no response (timeout)")
            break
        t = ev.type
        if t == EventType.NO_MORE_MSGS:
            if found == 0 and i == 0:
                log("queue empty — no messages waiting on the device")
            break
        if t == EventType.CONTACT_MSG_RECV:
            found += 1
            p = ev.payload
            prefix = str(p.get("pubkey_prefix", "")).lower()
            sender = prefix_names.get(prefix)
            who = sender if sender else f"unknown ({prefix})"
            snr = f", SNR {p['SNR']}" if "SNR" in p else ""
            log(f"DM #{found} from {who} [{_TXT_TYPE.get(p.get('txt_type'), p.get('txt_type'))}]"
                f" @ {fmt_ts(p.get('sender_timestamp'))}{snr}: {p.get('text', '')!r}")
        elif t == EventType.CHANNEL_MSG_RECV:
            found += 1
            p = ev.payload
            ch = await channel_name(p.get("channel_idx"))
            snr = f", SNR {p['SNR']}" if "SNR" in p else ""
            log(f"CHAN #{found} [{ch}] [{_TXT_TYPE.get(p.get('txt_type'), p.get('txt_type'))}]"
                f" @ {fmt_ts(p.get('sender_timestamp'))}{snr}: {p.get('text', '')!r}")
        elif t == EventType.CHANNEL_DATA_RECV:
            found += 1
            log(f"DATA #{found}: {dict(ev.payload)}")
        elif t == EventType.ERROR:
            log(f"ERROR reply: {dict(ev.payload or {})}")
            break
        else:
            log(f"unexpected event {t}: {dict(ev.payload or {})}")

    log(f"total messages in queue: {found}")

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