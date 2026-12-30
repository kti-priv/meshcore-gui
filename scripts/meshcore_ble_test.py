#!/usr/bin/env python3
"""
Preliminary BLE connectivity test for the MeshCore T096 companion radio,
via the XIAO nRF54L15 external HCI adapter (hci0).

Phases:
  1. scan    - confirm the device is discoverable through hci0
  2. gatt    - connect and enumerate the GATT database (NUS + DFU expected)
  3. pair+io - (with --pair) pair via an automated BlueZ D-Bus passkey agent,
               then write a 'status' command over NUS RX and print NUS TX replies

Usage:
  meshcore_ble_test.py [--pair] [--pin 123456]
  (any Python 3.12 with bleak/dbus-fast/meshcore, e.g. the pipx venv python)
"""

import argparse
import asyncio
import sys
import uuid

NUS_SERVICE = uuid.UUID("6E400001-B5A3-F393-E0A9-E50E24DCCA9E")
NUS_RX_CHAR = uuid.UUID("6E400002-B5A3-F393-E0A9-E50E24DCCA9E")  # host -> device
NUS_TX_CHAR = uuid.UUID("6E400003-B5A3-F393-E0A9-E50E24DCCA9E")  # device -> host
TARGET = "AA:BB:CC:DD:EE:FF"  # placeholder — set to your companion's MAC

# MeshCore companion binary protocol (see docs/companion_protocol.md)
CMD_APP_START = 0x01
CMD_DEVICE_QUERY = 0x16
RESP_DEVICE_INFO = 0x0D
RESP_SELF_INFO = 0x05
RESP_OK = 0x00
RESP_ERROR = 0x01
APP_NAME = b"qwen-cli"  # kept short to fit default MTU (20-byte payload)


def log(msg: str) -> None:
    print(f"[test] {msg}", flush=True)


async def phase_scan(duration: float = 8.0):
    from bleak import BleakScanner

    log(f"scanning for {duration:.0f}s ...")
    devices = await BleakScanner.discover(timeout=duration)
    target = None
    for d in devices:
        marker = "  <-- TARGET" if d.address.upper() == TARGET else ""
        log(f"  {d.address}  {d.name or '(unnamed)'}{marker}")
        if d.address.upper() == TARGET:
            target = d
    return target


async def phase_gatt():
    from bleak import BleakClient

    log(f"connecting to {TARGET} ...")
    client = BleakClient(TARGET)
    await client.connect()
    log(f"connected (MTU={client.mtu_size})")
    for svc in client.services:
        log(f"  service {svc.uuid}")
        for ch in svc.characteristics:
            log(f"    {ch.uuid}  {ch.properties}")
    return client


class BlueZPasskeyAgent:
    """Minimal BlueZ D-Bus agent that auto-answers passkey requests with a known PIN.

    The T096 is configured Display-Only (it shows the PIN on its screen), so
    BlueZ relays the device's PIN via DisplayPinCode and then asks this agent
    for the entered passkey via RequestPasskey.
    """

    def __init__(self, pin: str):
        self.pin = pin
        self.events = []
        self.bus = None

    async def start(self):
        from dbus_fast.aio import MessageBus
        from dbus_fast.constants import BusType, PropertyAccess
        from dbus_fast.message import Message
        from dbus_fast.service import ServiceInterface, dbus_method, dbus_property
        from bleak.backends.bluezdbus.utils import get_dbus_authenticator

        self.bus = MessageBus(bus_type=BusType.SYSTEM, auth=get_dbus_authenticator())
        await self.bus.connect()
        agent = self

        class Agent(ServiceInterface):
            @dbus_property(PropertyAccess.READ)
            def Version(self) -> "s":
                return "1.0"

            @dbus_property(PropertyAccess.READ)
            def Capabilities(self) -> "as":
                return ["KeyboardOnly", "NoInputNoOutput"]

            @dbus_method()
            def RequestAuthorization(self, device: "o") -> "s":
                agent.events.append(("RequestAuthorization", device))
                log("agent: RequestAuthorization -> yes")
                return "yes"

            @dbus_method()
            def RequestConfirmation(self, device: "o") -> None:
                agent.events.append(("RequestConfirmation", device))
                log("agent: RequestConfirmation -> ok")

            @dbus_method()
            def RequestPinCode(self, device: "o") -> "s":
                agent.events.append(("RequestPinCode", device))
                return "000000"

            @dbus_method()
            def DisplayPinCode(self, device: "o", pincode: "s") -> None:
                agent.events.append(("DisplayPinCode", device, pincode))
                log(f"agent: DisplayPinCode got '{pincode}'")
                if pincode != agent.pin:
                    log(f"agent: WARNING device PIN '{pincode}' != expected '{agent.pin}'")

            @dbus_method()
            def DisplayRequest(self, device: "o", message: "s", icon: "s") -> None:
                agent.events.append(("DisplayRequest", device, message))
                log(f"agent: DisplayRequest '{message}'")

            @dbus_method()
            def RequestPasskey(self, device: "o") -> "q":
                agent.events.append(("RequestPasskey", device))
                log(f"agent: RequestPasskey -> {agent.pin}")
                return int(agent.pin)

            @dbus_method()
            def Release(self) -> None:
                agent.events.append(("Release",))
                log("agent: Release")

        self.bus.export("/org/bluez/pyagent", Agent("org.bluez.Agent1"))
        await self.bus.call(
            Message(
                destination="org.bluez",
                path="/",
                interface="org.bluez.Main1",
                member="RegisterAgent",
                signature="os",
                body=["/org/bluez/pyagent", "meshcore-test-agent"],
            )
        )
        log("agent: registered with BlueZ")

    async def stop(self):
        if self.bus is None:
            return
        from dbus_fast.message import Message

        try:
            await self.bus.call(
                Message(
                    destination="org.bluez",
                    path="/",
                    interface="org.bluez.Main1",
                    member="UnregisterAgent",
                    signature="o",
                    body=["/org/bluez/pyagent"],
                )
            )
        except Exception:
            pass
        self.bus.disconnect()


def parse_device_info(frame: bytes):
    """Parse a RESP_CODE_DEVICE_INFO (0x0D) frame.

    Layout (see MyMesh.cpp handleCmdFrame):
      [0]     RESP_CODE_DEVICE_INFO
      [1]     FIRMWARE_VER_CODE
      [2]     MAX_CONTACTS / 2
      [3]     MAX_GROUP_CHANNELS
      [4:8]   ble_pin (4 bytes LE)
      [8:20]  build date (12 bytes)
      [20:60] manufacturer (40 bytes)
      [60:80] firmware version (20 bytes)
      [80]    isRepeatEn
      [81]    path_hash_mode
    """
    if len(frame) < 82:
        return None
    fw_ver_code = frame[1]
    max_contacts = frame[2] * 2
    max_channels = frame[3]
    ble_pin = int.from_bytes(frame[4:8], "little")
    build_date = frame[8:20].decode("utf-8", "replace").strip("\x00").strip()
    manufacturer = frame[20:60].decode("utf-8", "replace").strip("\x00").strip()
    firmware_version = frame[60:80].decode("utf-8", "replace").strip("\x00").strip()
    repeat_en = bool(frame[80])
    path_hash_mode = frame[81]
    return {
        "fw_ver_code": fw_ver_code,
        "max_contacts": max_contacts,
        "max_group_channels": max_channels,
        "ble_pin": ble_pin,
        "build_date": build_date,
        "manufacturer": manufacturer,
        "firmware_version": firmware_version,
        "repeat_enabled": repeat_en,
        "path_hash_mode": path_hash_mode,
    }


async def send_frame(client, frame: bytes, tag: str):
    log(f"{tag}: sending {frame.hex(' ')}")
    try:
        await client.write_gatt_char(NUS_RX_CHAR, frame, response=True)
        log(f"{tag}: write OK")
        return True
    except Exception as e:
        log(f"{tag}: write FAILED: {e!r}")
        return False


async def phase_pair_io(pin: str):
    from bleak import BleakClient

    agent = BlueZPasskeyAgent(pin)
    await agent.start()
    try:
        client = BleakClient(TARGET)
        await client.connect()
        log("connected, initiating pairing ...")
        try:
            await client.pair()
            log("pair() returned OK")
        except Exception as e:
            log(f"pair() raised: {e!r}")

        log(f"agent events: {agent.events}")

        # give the link a moment to settle after pairing
        await asyncio.sleep(1.0)

        # subscribe to device notifications
        received = []
        got_device_info = asyncio.Event()

        def on_notify(characteristic, data):
            received.append(bytes(data))
            log(f"NUS TX: {len(data)} bytes: {data[:40].hex(' ')}")
            if len(data) > 0 and data[0] == RESP_DEVICE_INFO:
                got_device_info.set()

        await client.start_notify(NUS_TX_CHAR, on_notify)

        # proper MeshCore handshake: APP_START then DEVICE_QUERY
        app_start = bytes([CMD_APP_START]) + b"\x00" * 7 + APP_NAME
        await send_frame(client, app_start, "CMD_APP_START")
        await asyncio.sleep(0.5)
        device_query = bytes([CMD_DEVICE_QUERY, 0x03])
        await send_frame(client, device_query, "CMD_DEVICE_QUERY")

        try:
            await asyncio.wait_for(got_device_info.wait(), timeout=8.0)
        except asyncio.TimeoutError:
            log("no DEVICE_INFO frame within 8s")

        # small grace period to collect any extra frames
        await asyncio.sleep(1.5)
        await client.stop_notify(NUS_TX_CHAR)

        # report
        if got_device_info.is_set():
            for f in received:
                if len(f) > 0 and f[0] == RESP_DEVICE_INFO:
                    info = parse_device_info(f)
                    if info:
                        log("device info decoded:")
                        for k, v in info.items():
                            print(f"    {k}: {v}", flush=True)
        else:
            log(f"frames received (raw): {received}")

        await client.disconnect()
        log("disconnected")
    finally:
        await agent.stop()


async def main():
    global TARGET
    ap = argparse.ArgumentParser()
    ap.add_argument("--pair", action="store_true", help="run pairing + NUS I/O test")
    ap.add_argument("--addr", default=TARGET, help="target BLE MAC")
    ap.add_argument("--pin", default="123456", help="BLE passkey")
    args = ap.parse_args()
    TARGET = args.addr

    target = await phase_scan()
    if target is None:
        log(f"ERROR: target {TARGET} not found in scan")
        return 1
    log(f"target found: {target.name} @ {target.address}")

    client = await phase_gatt()
    if client.is_connected:
        await client.disconnect()
    log("GATT phase done")

    if args.pair:
        await phase_pair_io(args.pin)

    log("ALL DONE")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        sys.exit(130)
