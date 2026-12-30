#!/usr/bin/env python3
"""Throwaway: DM -> ACK end-to-end test against a distant repeater."""
import asyncio
import logging
import time

from meshcore import BLEConnection, EventType, MeshCore

ADDR = "AA:BB:CC:DD:EE:FF"  # placeholder — set to your companion's MAC
PIN = "123456"
TARGET_PREFIX = "deadbeef"  # pubkey prefix of your test target


def log(msg):
    print(f"[ack-test {time.strftime('%H:%M:%S')}] {msg}", flush=True)


async def main():
    logging.basicConfig(level=logging.WARNING)
    cx = BLEConnection(address=ADDR, pin=PIN)
    mc = MeshCore(cx, only_error=True, auto_reconnect=False)
    log("connecting ...")
    res = await asyncio.wait_for(mc.connect(), timeout=25)
    if res is None or res.type.name == "ERROR":
        log(f"connect failed: {res}")
        return 1

    acks = []

    def on_ack(ev):
        acks.append((time.time(), ev.payload, ev.attributes))
        log(f"ACK event: payload={ev.payload} attrs={ev.attributes}")

    mc.subscribe(EventType.ACK, on_ack)

    ev = await mc.commands.get_contacts(timeout=15)
    p = ev.payload
    contacts = list(p.values()) if isinstance(p, dict) else (p or [])
    target = next(
        (c for c in contacts if str(c.get("public_key", "")).startswith(TARGET_PREFIX)),
        None)
    if target is None:
        log(f"target {TARGET_PREFIX}... not found in contacts")
        return 1
    log(f"target: {target.get('adv_name')} type={target.get('type')} "
        f"key={str(target.get('public_key'))[:16]}... "
        f"out_path_len={target.get('out_path_len')} last_advert={target.get('last_advert')}")

    async def snap(label):
        out = {}
        try:
            e = await mc.commands.get_stats_packets()
            if e is not None and e.type == EventType.STATS_PACKETS:
                out["packets"] = dict(e.payload)
                log(f"{label} packets: {out['packets']}")
        except Exception as exc:
            log(f"{label} packets failed: {exc!r}")
        return out

    t0 = await snap("T0")
    log("sending DM 'test' (up to 3 attempts, flood fallback after 2, 20s ack-wait each) ...")
    t_send = time.time()
    result = None
    try:
        result = await asyncio.wait_for(
            mc.commands.send_msg_with_retry(
                target, "test", max_attempts=3, flood_after=2, timeout=20),
            timeout=150)
    except Exception as exc:
        log(f"send raised: {exc!r}")
    log(f"send_msg_with_retry took {time.time() - t_send:.1f}s -> "
        f"{'ACKED' if result is not None else 'no ACK'}")
    if result is not None:
        log(f"acked result payload: {result.payload}")

    t1 = await snap("T1")
    a, b = t0.get("packets") or {}, t1.get("packets") or {}
    log("--- packet deltas (T1 - T0) ---")
    for k in a:
        if isinstance(a[k], (int, float)) and isinstance(b.get(k), (int, float)):
            d = b[k] - a[k]
            log(f"  {k}: {a[k]} -> {b[k]} ({d:+})" + ("  <-- CHANGED" if d else ""))
    log(f"total ACK events: {len(acks)}")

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
    log("done")
    return 0 if result is not None else 2


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("interrupted", flush=True)
        raise SystemExit(130)
