#!/usr/bin/env python3
"""Pair a MeshCore companion node via bluetoothctl in a pty.

bluetoothctl's built-in agent uses KeyboardDisplay capabilities, which
negotiates passkey entry correctly for MeshCore companions (MITM required).
A custom dbus agent advertising NoInputNoOutput gets downgraded to Just
Works, which the device rejects -> org.bluez.Error.AuthenticationFailed.

Usage: meshcore_pair.py [MAC] [PIN]
"""

import os
import pty
import select
import sys
import time

DEFAULT_MAC = "AA:BB:CC:DD:EE:FF"  # placeholder — pass your companion MAC as the first arg
DEFAULT_PIN = "123456"


def run_bluetoothctl(mac: str, pin: str) -> int:
    pid, fd = pty.fork()
    if pid == 0:  # child
        os.execvp("bluetoothctl", ["bluetoothctl"])

    def read_until(patterns, timeout):
        buf = ""
        deadline = time.time() + timeout
        while time.time() < deadline:
            r, _, _ = select.select([fd], [], [], 0.5)
            if fd not in r:
                continue
            try:
                data = os.read(fd, 4096).decode("utf-8", "replace")
            except OSError:
                break
            if not data:
                break
            buf += data
            sys.stdout.write(data)
            sys.stdout.flush()
            for p in patterns:
                if p in buf:
                    return buf, p
        return buf, None

    try:
        read_until(["[bluetooth]#"], 8)
        os.write(fd, f"pair {mac}\n".encode())

        buf, hit = read_until(
            ["Enter passkey", "Pairing successful", "Failed", "already been paired", "[bluetooth]#"],
            20,
        )
        if hit == "Enter passkey":
            os.write(fd, (pin + "\n").encode())
            buf, hit = read_until(
                ["Pairing successful", "Failed", "[bluetooth]#"], 20
            )

        os.write(fd, b"quit\n")
        time.sleep(0.5)
        return 0 if "Pairing successful" in buf else 1
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass


if __name__ == "__main__":
    mac = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_MAC
    pin = sys.argv[2] if len(sys.argv) > 2 else DEFAULT_PIN
    sys.exit(run_bluetoothctl(mac, pin))
