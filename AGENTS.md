# AGENTS.md

Guidance for AI coding agents working in this repository.

## What this is

MeshCore companion desktop GUI: a PySide6 app that talks to a MeshCore radio
node over BLE via the `meshcore` Python library. Hard UI rule: sidebar
(page-stack) navigation — tabs were explicitly ruled out by the user. Do not
add tabs.

General coding guidelines and human onboarding live in `CONTRIBUTING.md`;
this file is the agent-facing layer (layout, commands, pitfalls).

## Layout

Package layout: modules live under `meshcore_gui/` and import each other
relatively; `pyproject.toml` at the repo root packages them and exposes the
`meshcore-gui` console command.

- `meshcore_gui/main.py` — entry point; `meshcore_gui/__main__.py` supports
  `python -m meshcore_gui`
- `meshcore_gui/backend.py` — `MeshBackend` QObject: asyncio worker thread,
  BLE link, protocol commands. All backend→UI communication goes through Qt
  signals.
- `meshcore_gui/history.py` — SQLite chat persistence
  (`~/.local/share/meshcore_gui/history.db`)
- `meshcore_gui/{chat_page,config_page,diagnostics_page,tools_page}.py` —
  pages; wired by `sidebar.py` + `mainwindow.py`; `style.py` holds the
  stylesheet
- `scripts/` — throwaway test scripts (offscreen smokes + on-air live checks),
  not part of the shipped app

## Commands

- Install: `pipx install .` (editable while developing:
  `pipx install --editable .`). Run: `meshcore-gui --addr <MAC>`; a bare run
  exits with a usage hint.
- Offscreen smokes (no radio needed, fake backend signals): run with an
  interpreter that has the deps (e.g. the pipx venv's python):
  `scripts/_chat_smoke.py` and `scripts/_tools_smoke.py`
- On-air live checks (radio required): `scripts/_tools_live.py`,
  `scripts/_tools_live2.py`, `scripts/_history_live.py`
- No unit-test framework and no linter config; verify with `py_compile` plus
  the smokes above.

## Conventions

- Do not commit or push: the user owns git (staging, commits, pushes). Leave
  changes in the working tree for review.
- New pages go into the `sidebar.py` page list and the `mainwindow.py` stack.
- Backend methods run on the asyncio thread; widgets are only touched from the
  main thread. Cross that boundary with signals, never direct calls.
- Chat identity keys are shared between UI and DB: `chan:<idx>` and
  `dm:<first 6 hex chars of the pubkey>`. Keep both sides in sync.
- Smoke scripts are throwaway by design: `QT_QPA_PLATFORM=offscreen`, emit
  backend signals directly with fake data, save screenshots next to themselves.

## Radio-side pitfalls

- Single BLE client: a connected phone app suppresses advertising. If the node
  is bonded but unreachable, suspect a zombie ACL link (`bluetoothctl info
  <MAC>` shows `Connected: yes` while the device stops advertising); fix with
  `bluetoothctl disconnect <MAC>`.
- Pairing requires MITM: the host agent must advertise KeyboardDisplay. Use
  `scripts/meshcore_pair.py MAC PIN`; a custom NoInputNoOutput agent dies with
  `AuthenticationFailed` before any agent callback. The BLE PIN is only
  applied at boot — a runtime PIN change needs a node reboot.
- Live companion: the operator's LilyGo T-Beam; its MAC is deliberately not in
  the repo (pass it via `--addr`). The Heltec T096 stopped advertising
  ~2026-12-28 (board reflashed as a repeater).
- Only chat/room contacts (type 1/3) ACK DMs; repeaters (type 2) only repeat
  and answer admin CLI. Discover replies are rate-limited (4 per 2 min).
  Remote CLI (`send_cmd`) is admin-ACL-gated on the target — silence means
  "not an admin OR unhandled command", not a broken link.
- The companion buffers only its own offline queue in RAM (~16 slots), drained
  by whichever client is connected. That lossiness is why `history.py`
  exists; do not remove or bypass it.

## Tooling-side pitfalls

- `QApplication.processEvents()` does not honour `deleteLater()` in this Qt
  build. Offscreen harnesses that grab screenshots must spin a real event
  loop (`QTimer.singleShot(ms, app.quit); app.exec()`) or stale widgets and
  un-laid-out rows show up in the image.
- No manual venv: install via pipx (`pipx install .`). Scripts in `scripts/`
  put the repo root on `sys.path` themselves, so they exercise the source
  tree; run them with an interpreter that has the deps (e.g. the pipx venv's
  python).