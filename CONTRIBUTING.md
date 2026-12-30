# Contributing

This repo is a PySide6 desktop GUI for MeshCore companion nodes over BLE —
see `README.md` for what it does, hardware, and how to run it. AI agents:
read `AGENTS.md` first; it carries the agent-specific layer (layout,
commands, radio/tooling pitfalls).

## Setting up

- Python 3.12 on Linux with BlueZ and a BLE-capable adapter (README
  Prerequisites). No radio is needed for most changes: the offscreen smokes
  in `scripts/` fake the backend and render every page.
- Editable install so edits take effect immediately: `pipx install --editable .`
  (re-run `pipx install .` after adding dependencies).

## Coding guidelines

- **Style:** PEP 8, 4-space indent, ~80-column soft limit like the rest of
  the tree; module docstrings on every file; type hints where they help.
  Match the surrounding code over dogma.
- **Threading boundary (hard rule):** backend work runs on the asyncio worker
  thread; widgets are only touched from the main thread. Cross via Qt
  signals, never direct calls.
- **Navigation (hard rule):** sidebar over a page stack. Tabs were explicitly
  ruled out; new pages go into the `sidebar.py` page list and the
  `mainwindow.py` stack.
- **Errors:** validate only at boundaries (BLE, protocol parsing, the DB);
  internal code trusts its own types. Degrade instead of crashing when an
  optional subsystem fails — the history store is the model (unwritable DB →
  warn and continue, never raise into the UI) — but show failures honestly:
  a failed probe or undelivered message gets a visible, retryable state,
  never a silent swallow.
- **Identity keys:** chat keys `chan:<idx>` and `dm:<first 6 hex of pubkey>`
  are shared between UI and DB; keep both sides in sync.
- **Dependencies:** keep `pyproject.toml` minimal. A new dependency needs a
  line in README Prerequisites (with `pipx inject` notes for optional ones,
  e.g. `dbus-fast`).
- **No operator data:** live scripts and docs must not embed MACs, node
  names, or channel names — placeholders only. The tree was scrubbed of
  operator identifiers on 2026-12-30; don't reintroduce any.

## Verifying changes

There is no unit-test framework and no linter config; the loop is:

1. `py_compile` everything you touched;
2. run the offscreen smokes with an interpreter that has the deps (e.g. the
   pipx venv python): `scripts/_chat_smoke.py`, `scripts/_tools_smoke.py`;
3. if you touched a page, extend or adjust the matching smoke and re-check
   its screenshot (the harnesses must spin a real event loop before
   `grab()` — see AGENTS.md).

On-air checks (`scripts/_tools_live*.py`, `scripts/_history_live.py`) only
when a radio is available; they talk to real nodes — mind the discover
rate limit (4 per 2 min) and the admin-ACL silence semantics.

## Commits

- Imperative-mood subject line (~72 chars max), scope prefix when useful
  (`chat: …`, `tools: …`, `docs: …`).
- One logical change per commit.
- Keep operator-identifying data out of history entirely, not just the tree.