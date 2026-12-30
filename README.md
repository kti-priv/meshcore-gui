# MeshCore Companion GUI

A PySide6 desktop GUI for [MeshCore](https://github.com/meshcore-dev/MeshCore)
companion radio nodes, speaking the companion binary protocol over BLE
(Nordic UART) via the `meshcore` Python library. Sidebar navigation over a
page stack: Chats, Node (config), Diagnostics, Tools; Map is planned.

## Tested hardware

**Companion nodes** (the BLE peer the GUI connects to):

| Board | Firmware | Notes |
|---|---|---|
| LilyGo T-Beam (ESP32) | companion v1.19.0-a292187 | primary dev/verification node (advert name and MAC are operator-specific; pass them via `--addr`) |
| Heltec T096 (nRF52840 + SX1262, rev V0.2) | `companion_radio_ble` v1.18.0-81dbae5 | tested Nov–Dec 2026; board later reflashed as a repeater, no longer a companion target |

**Host Bluetooth:** any BLE-capable adapter (built-in radio or USB dongle)
with BlueZ; development was done against a Seeed XIAO nRF54L15 USB adapter —
see the note under Prerequisites.

**Mesh peers exercised:** the operator's own repeater (a reflashed T096), a
distant type-2 repeater ~1.5 km away (marginal SNR), and chat/room nodes for
DM+ACK probes and remote CLI. Radio settings during testing were the
firmware build defaults (EU868): 869.618 MHz / 62.5 kHz / SF8 / CR8 / tx 22.

## Prerequisites

- Linux with BlueZ and a BLE-capable Bluetooth adapter (anything BlueZ can
  bring up — built-in radio or USB dongle).

  > Note (dev machine only): the host adapter here is a Seeed XIAO nRF54L15,
  > which appears as `hci0` via hci_uart (udev symlink `/dev/xiao-nrf54-hci`;
  > `xiao-nrf54-hci.service` runs `btattach -B /dev/xiao-nrf54-hci -S 115200`).
  > Nothing else in this repo depends on that board.
- Python 3.12 (tested with 3.12.3). Install with pipx (isolated env, command
  on PATH; system pip is PEP 668-locked): `pipx install .`, or
  `pipx install --editable .` while developing. Dependencies
  (`PySide6-Essentials>=6.12`, `meshcore>=2.3`, which pulls `bleak`,
  `pycayennelpp`, `pycryptodome`, `pyserial-asyncio-fast`) come in
  automatically; `dbus-fast` is only needed for `scripts/meshcore_ble_test.py`
  (`pipx inject meshcore-gui dbus-fast` if you want it in that env).
- **Pairing:** MeshCore companions require MITM, so pair through bluetoothctl's
  KeyboardDisplay agent — `scripts/meshcore_pair.py MAC PIN` drives it over a
  pty. PIN rules: default `123456`, or a random per-boot PIN shown on the
  node's display; the node reports its active PIN in DEVICE_INFO; a runtime
  PIN change only takes effect after a node reboot.
- **Single BLE client:** a connected phone app suppresses advertising and
  blocks other clients. If a bonded node seems unreachable while
  `bluetoothctl info` shows `Connected: yes` but it stops advertising, clear
  the zombie ACL link with `bluetoothctl disconnect <MAC>`.

## Starting it

```sh
meshcore-gui --addr <your-node-mac>                 # required; bare run shows usage
meshcore-gui --addr <your-node-mac> --pin 123456   # PIN defaults to 123456 anyway
meshcore-gui --verbose                             # debug logging to stderr
```

`python -m meshcore_gui` also works in any environment where the package is
installed.

`--addr` is required (your companion's BLE MAC); `--pin` defaults to the
firmware default `123456`. Connect
from the sidebar button once the window is up. Chat history is persisted
automatically to `~/.local/share/meshcore_gui/history.db` (the companion only
buffers its own offline queue in RAM, so without this, messages are lost on
reboot or client swaps).

## Layout

- `pyproject.toml` — packaging; console command `meshcore-gui`
- `meshcore_gui/main.py` — entry point (argparse: `--addr`, `--pin`,
  `--verbose`); `meshcore_gui/__main__.py` supports `python -m meshcore_gui`
- `meshcore_gui/backend.py` — `MeshBackend` QObject: asyncio worker thread,
  BLE link, protocol commands; all backend→UI traffic goes through Qt signals
- `meshcore_gui/history.py` — SQLite message persistence
- `meshcore_gui/{chat_page,config_page,diagnostics_page,tools_page,sidebar,
  mainwindow,style}.py` — UI
- `scripts/` — throwaway diagnostic/test scripts, not part of the app

## Tests

The scripts import the source tree directly (they put the repo root on
`sys.path`); run them with any interpreter that has the deps, e.g. the pipx
one: `~/.local/share/pipx/venvs/meshcore-gui/bin/python scripts/_chat_smoke.py`.

- Offscreen smokes (no radio, fake backend signals):
  `scripts/_chat_smoke.py`, `scripts/_tools_smoke.py`
- On-air live checks (radio required): `scripts/_tools_live.py`,
  `scripts/_tools_live2.py`, `scripts/_history_live.py`
- BLE bring-up/pairing helpers: `scripts/meshcore_ble_test.py`,
  `scripts/meshcore_pair.py`

## Known limitations

- Remote CLI (`send_cmd`) is admin-ACL-gated on the target node: silence means
  "not an admin, or the command isn't handled there", not a broken link.
- Only chat/room contacts (type 1/3) ACK direct messages; repeaters (type 2)
  never do, by firmware design.
- The Map page is planned but disabled.

## License

MIT — see [LICENSE](LICENSE).

## AI assistance

This project was built interactively with the Qwen Code CLI talking to local
models (llama.cpp). Per the usage log, these model identities served the work
in this directory:

| Period | Model | Scope |
|---|---|---|
| Nov 2026 | Cold Fusion 27B (`Qwen3.8-27B-Cold-Fusion…Q4_K_M` GGUF, local) + a brief `qwen-cold-fusion-vision` alias on 2026-11-25 | radio bring-up that predates the GUI (T096 firmware, BLE pairing, RF diagnostics); a few of those helper scripts carried over |
| since 2026-12-28 | `qwen4` (local router preset) | the GUI itself: pages, history/unread badges, live checks, packaging, docs |