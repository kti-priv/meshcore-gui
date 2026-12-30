"""Qt bridge around the async `meshcore` client.

The meshcore library owns an asyncio event loop (BLE I/O, command/response
matching, event dispatch).  Qt runs its own main loop, so this backend keeps
the asyncio loop on a private worker thread and hops every result into the
GUI thread through Qt signals (thread-safe by construction).

Public methods are meant to be called from the GUI thread only.
"""

import asyncio
import hashlib
import logging
import threading
import time

from PySide6.QtCore import QObject, Signal

from meshcore import BLEConnection, EventType, MeshCore
from meshcore.packets import BinaryReqType

from .history import MessageHistory

log = logging.getLogger("meshcore_gui.backend")


def _clean(payload):
    """Copy a library payload dict, hex-encoding raw bytes fields."""
    if not isinstance(payload, dict):
        return {"value": payload}
    out = {}
    for key, value in payload.items():
        if isinstance(value, (bytes, bytearray)):
            out[key] = value.hex()
        elif isinstance(value, dict):
            out[key] = _clean(value)
        else:
            out[key] = value
    return out


def _log_future_exception(fut):
    try:
        exc = fut.exception()
    except Exception:
        return
    if exc is not None:
        log.error("meshcore task failed: %r", exc)


_STATS_KINDS = (
    ("radio", "get_stats_radio", EventType.STATS_RADIO),
    ("packets", "get_stats_packets", EventType.STATS_PACKETS),
    ("core", "get_stats_core", EventType.STATS_CORE),
)

_RF_CHECK_EVENTS = (
    EventType.CHANNEL_MSG_RECV, EventType.CONTACT_MSG_RECV,
    EventType.ADVERTISEMENT, EventType.NEW_CONTACT,
    EventType.ACK, EventType.PATH_UPDATE, EventType.MESSAGES_WAITING,
)

# Mesh (receive-side) events surfaced in the diagnostics packet log.  TX is
# logged explicitly by the send paths (see _log_tx) instead: the firmware only
# answers a DM send with MSG_SENT, while a channel send returns a bare OK that
# carries nothing loggable, so subscribing to MSG_SENT alone would miss every
# channel TX.  RAW_DATA carries RSSI/SNR for undecoded frames.
_PACKET_LOG_EVENTS = (
    EventType.CONTACT_MSG_RECV, EventType.CHANNEL_MSG_RECV,
    EventType.ADVERTISEMENT, EventType.PATH_UPDATE, EventType.NEW_CONTACT,
    EventType.ACK, EventType.MESSAGES_WAITING,
    EventType.RAW_DATA, EventType.RX_LOG_DATA,
)

_LOG_TEXT_CLIP = 80

# retransmissions of one send come back from neighbouring nodes within a
# few seconds; the window only bounds how long a sent row stays an echo
# target (candidates come from the persisted history, so the window may
# be generous — echoes keep matching across GUI restarts)
_ECHO_WINDOW_S = 300

# The firmware prepends the sending node's name ("<name>: ") to every
# channel post (BaseChatMesh::sendGroupMessage), so the prefix is the only
# source-node signal a channel frame carries; the chat page colours
# senders with the same rules.
_NON_NAME_PREFIXES = {"re", "fw", "note", "http", "https", "www"}


def split_name_prefix(text):
    """Split a channel post into (sender name or None, body without the
    prefix).  Plain string scan: the prefix ends at the first colon, at
    most 40 chars in, with no newline before it.  A leading token that is
    not name-like (URL, "Re:", ...) is part of the body, not a sender."""
    text = str(text or "")
    cut = text.find(":")
    head = text[:cut] if cut != -1 else ""
    if (0 < len(head) <= 40 and "\n" not in head
            and any(c.isalnum() for c in head)
            and head.lower() not in _NON_NAME_PREFIXES):
        return head, text[cut + 1:]
    return None, text


def _msg_hash(sender_ts, text):
    """Correlation key the library itself uses for channel frames: the
    first 4 bytes of SHA256(sender_timestamp LE || text bytes), as hex
    (meshcore reader.py CHANNEL_MSG_RECV / meshcore_parser msg_hash)."""
    try:
        ts_bytes = int(sender_ts).to_bytes(4, "little")
    except (TypeError, ValueError, OverflowError):
        return None
    raw = str(text or "").encode("utf-8", "ignore")
    return hashlib.sha256(ts_bytes + raw).digest()[0:4].hex()


def _format_path(hex_path, hash_size=None):
    """Render raw path-hash hex as per-hop tokens ("a1b2c3→d4e5f6") the way
    the phone app does; keep the raw string when grouping is not exact."""
    path = str(hex_path or "")
    if not path:
        return ""
    size = hash_size if isinstance(hash_size, int) and 1 <= hash_size <= 4 else 3
    chars = 2 * size
    if len(path) % chars:
        return path
    return "→".join(path[i:i + chars] for i in range(0, len(path), chars))


def _diff_stats(t0, t1):
    """Row-wise before/after/delta for every numeric counter in both snapshots."""
    rows = []
    for kind in ("radio", "packets", "core"):
        a, b = t0.get(kind) or {}, t1.get(kind) or {}
        for key, va in a.items():
            vb = b.get(key)
            if (isinstance(va, (int, float)) and isinstance(vb, (int, float))
                    and not isinstance(va, bool) and not isinstance(vb, bool)):
                rows.append({"kind": kind, "key": key,
                             "before": va, "after": vb, "delta": vb - va})
    return rows


class MeshBackend(QObject):
    """Owns the MeshCore client on a private asyncio loop."""

    connection_changed = Signal(bool)
    status_message = Signal(str)
    self_info = Signal(dict)
    device_info = Signal(dict)
    battery = Signal(dict)
    device_time = Signal(int)
    channels_loaded = Signal(list)
    contacts_loaded = Signal(dict)
    contact_message = Signal(dict)
    channel_message = Signal(dict)
    channel_echo = Signal(dict)  # mesh echo of our own channel send
    send_ack = Signal(dict)
    command_result = Signal(str, bool, str)
    send_outcome = Signal(str, bool, str)  # ref, ok, detail
    message_stored = Signal(str, int)  # ref (chat key), persisted row id
    stats_updated = Signal(dict)
    rf_check_progress = Signal(str)
    rf_check_result = Signal(dict)
    packet_log = Signal(dict)  # {"ts", "kind", "text"} mesh event summaries
    probe_progress = Signal(str)
    probe_result = Signal(dict)  # {"kind", "target", "ok", ...} or {"error": ...}
    cli_output = Signal(dict)  # {"ts", "target", "kind", "text"} CLI console entry
    history_loaded = Signal(dict)  # chat_key -> [{"dir","ts","text",...}]

    def __init__(self, address: str, pin: str, parent=None):
        super().__init__(parent)
        self._address = address
        self._pin = pin
        self._loop = None
        self._thread = None
        self._mc = None
        self._connected = False
        self._rf_running = False
        self._rf_cancel = None
        self._probe_running = False
        self._probe_cancel = None
        self._contacts = {}        # public_key -> contact dict, for probes/CLI
        self._contact_names = {}   # public_key -> adv_name, for packet log
        self._channel_names = {}   # channel_idx -> name, for packet log
        self._channel_idx_by_name = {}  # name -> channel_idx, for RF-log echoes
        self._self_name = ""  # our node name, from SELF_INFO (echo source match)
        self._history = MessageHistory()

    @property
    def address(self) -> str:
        """The BLE MAC the GUI connects with (from --addr)."""
        return self._address

    # ------------------------------------------------------------------ #
    # lifecycle
    # ------------------------------------------------------------------ #
    def start(self):
        """Start the asyncio worker thread (idempotent)."""
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run_loop, name="meshcore-io", daemon=True
        )
        self._thread.start()
        deadline = time.monotonic() + 5.0
        while self._loop is None and time.monotonic() < deadline:
            time.sleep(0.01)

    def shutdown(self):
        """Disconnect the device and stop the worker loop (idempotent)."""
        loop, thread = self._loop, self._thread
        if thread is None:
            return
        self._thread = None
        self._loop = None
        if loop is not None and loop.is_running():
            def _stop():
                async def _close():
                    await self._teardown()
                    loop.stop()
                asyncio.ensure_future(_close())
            loop.call_soon_threadsafe(_stop)
        # bounded: graceful (5s) + forced (3s) teardown must fit inside join
        thread.join(timeout=9)
        self._mc = None

    async def _teardown(self):
        """Best-effort BLE teardown of whatever link is still up."""
        mc = self._mc
        log.info("teardown: starting (mc %s)", "present" if mc is not None else "absent")
        if mc is not None:
            await self._bring_link_down(mc, timeout=5)
        log.info("teardown: done")

    async def _bring_link_down(self, mc, timeout):
        """Graceful mc.disconnect(), then force the BLE client down if needed.

        The library skips its own disconnect once its state machine considers
        the link down (e.g. a cancelled auto-reconnect mid-connect), and a
        hung disconnect would otherwise block loop.stop() until the process
        is killed -- either way the ACL link outlives the GUI and the device
        stops advertising (zombie link) until a manual `bluetoothctl disconnect`.
        """
        self._stop_reconnects(mc)
        # Capture the client reference BEFORE disconnecting: the library's
        # handle_disconnect resets BLEConnection.client to None mid-teardown.
        client = None
        try:
            client = mc.connection_manager.connection.client
        except Exception as exc:
            log.warning("link-down: cannot reach BLE client: %r", exc)
        try:
            await asyncio.wait_for(mc.disconnect(), timeout=timeout)
            log.info("link-down: graceful disconnect done")
        except Exception as exc:
            log.warning("link-down: graceful disconnect failed: %r", exc)
        try:
            if client is not None and client.is_connected:
                await asyncio.wait_for(client.disconnect(), timeout=3)
                log.info("link-down: forced BLE disconnect done")
        except Exception as exc:
            log.warning("link-down: forced BLE disconnect failed: %r", exc)

    def _run_loop(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_forever()
        finally:
            try:
                pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                if pending:
                    log.info(
                        "loop closing with %d pending task(s): %s",
                        len(pending), [t.get_name() for t in pending],
                    )
                    try:
                        loop.run_until_complete(
                            asyncio.wait_for(
                                asyncio.gather(*pending, return_exceptions=True),
                                timeout=3.0,
                            )
                        )
                    except asyncio.TimeoutError:
                        log.warning("pending tasks did not finish in 3s; abandoning")
            finally:
                loop.close()

    def _schedule(self, coro):
        loop = self._loop
        if loop is None or loop.is_closed():
            coro.close()
            return
        fut = asyncio.run_coroutine_threadsafe(coro, loop)
        fut.add_done_callback(_log_future_exception)

    # ------------------------------------------------------------------ #
    # public API (GUI thread)
    # ------------------------------------------------------------------ #
    def connect_device(self):
        self._schedule(self._do_connect())

    def disconnect_device(self):
        self._schedule(self._do_disconnect())

    def refresh_device_data(self):
        mc = self._mc
        if mc is not None:
            self._schedule(self._fetch_device_data(mc))

    def send_private_message(self, dst, text, ref=""):
        self._schedule(self._send_private(dst, text, ref))

    def send_channel_message(self, chan_idx, text, ref=""):
        self._schedule(self._send_channel(chan_idx, text, ref))

    def refresh_stats(self):
        mc = self._mc
        if mc is None:
            return
        self._schedule(self._fetch_stats(mc))

    def is_rf_check_running(self):
        return self._rf_running

    def run_rf_check(self, channel_idx, text, listen_secs, reply_wait_secs):
        if self._rf_running:
            self.rf_check_progress.emit("RF check already running")
            return
        if self._probe_running:
            self.rf_check_progress.emit("a node probe is already running")
            return
        mc = self._mc
        if mc is None:
            self.rf_check_result.emit({"error": "not connected"})
            return
        self._rf_running = True
        self._rf_cancel = threading.Event()
        self._schedule(self._do_rf_check(
            mc, int(channel_idx), str(text),
            float(listen_secs), float(reply_wait_secs)))

    def cancel_rf_check(self):
        if self._rf_cancel is not None:
            self._rf_cancel.set()

    def is_probe_running(self):
        return self._probe_running

    def run_probe(self, contact_key, kind="auto"):
        if self._probe_running:
            self.probe_progress.emit("a node probe is already running")
            return
        if self._rf_running:
            self.probe_progress.emit("RF check already running")
            return
        mc = self._mc
        if mc is None:
            self.probe_result.emit({"error": "not connected"})
            return
        contact = self._contacts.get(contact_key)
        if contact is None:
            self.probe_result.emit(
                {"error": f"unknown contact {str(contact_key)[:12]}"})
            return
        self._probe_running = True
        self._probe_cancel = threading.Event()
        self._schedule(self._do_probe(mc, contact, str(kind or "auto")))

    def cancel_probe(self):
        if self._probe_cancel is not None:
            self._probe_cancel.set()

    def run_local_cli(self, cmd):
        mc = self._mc
        cmd = str(cmd or "").strip()
        if not cmd:
            return
        if mc is None:
            self._cli_entry("local", "error", "not connected")
            return
        self._schedule(self._do_local_cli(mc, cmd))

    def send_remote_cli(self, contact_key, cmd):
        mc = self._mc
        cmd = str(cmd or "").strip()
        if not cmd:
            return
        if mc is None:
            self._cli_entry("?", "error", "not connected")
            return
        contact = self._contacts.get(contact_key)
        if contact is None:
            self._cli_entry("?", "error",
                            f"unknown contact {str(contact_key)[:12]}")
            return
        self._schedule(self._do_remote_cli(mc, contact, cmd))

    def set_device_name(self, name):
        self._run_command("set name", lambda mc: mc.commands.set_name(name))

    def set_device_coords(self, lat, lon):
        self._run_command("set coords", lambda mc: mc.commands.set_coords(lat, lon))

    def set_tx_power(self, value):
        self._run_command("set tx power", lambda mc: mc.commands.set_tx_power(value))

    def set_radio_params(self, freq, bw, sf, cr):
        self._run_command(
            "set radio params",
            lambda mc: mc.commands.set_radio(freq, bw, sf, cr),
        )

    def reboot_device(self):
        mc = self._mc
        if mc is None:
            self.command_result.emit("reboot", False, "not connected")
            return
        self.status_message.emit("rebooting device ...")

        async def _reboot():
            try:
                await mc.commands.reboot()
            except Exception as exc:  # the link dropping is expected
                log.debug("reboot command ended: %r", exc)

        self._schedule(_reboot())

    # ------------------------------------------------------------------ #
    # internals (asyncio loop thread)
    # ------------------------------------------------------------------ #
    async def _do_connect(self):
        self.status_message.emit(f"connecting to {self._address} ...")
        try:
            cx = BLEConnection(address=self._address, pin=self._pin)
            mc = MeshCore(cx, only_error=True, auto_reconnect=True)
            try:
                # channel posts in the RF log (0x88) are AES-encrypted; the
                # library decrypts them with the channel secrets it keeps,
                # which is the only way an echo of our own send is readable
                mc.set_decrypt_channel_logs(True)
            except Exception:
                log.debug("channel log decryption unavailable")
            res = await asyncio.wait_for(mc.connect(), timeout=25)
        except asyncio.TimeoutError:
            self._connected = False
            self.connection_changed.emit(False)
            self.status_message.emit("connect failed: timeout")
            return
        except Exception as exc:
            self._connected = False
            self.connection_changed.emit(False)
            self.status_message.emit(f"connect failed: {exc}")
            return
        if res is None or res.type == EventType.ERROR:
            self._connected = False
            self.connection_changed.emit(False)
            self.status_message.emit("connect failed: no reply from device")
            try:
                await mc.disconnect()
            except Exception:
                pass
            return
        self._mc = mc
        self._connected = True
        if isinstance(res.payload, dict):
            self.self_info.emit(dict(res.payload))
        self.connection_changed.emit(True)
        self.status_message.emit("connected")
        await self._bootstrap(mc)

    async def _do_disconnect(self):
        mc, self._mc = self._mc, None
        self._connected = False
        if mc is not None:
            await self._bring_link_down(mc, timeout=8)
        self.connection_changed.emit(False)
        self.status_message.emit("disconnected")

    @staticmethod
    def _stop_reconnects(mc):
        """Prevent auto-reconnect from racing a manual disconnect.

        BLEConnection.handle_disconnect resets self.client to None and fires
        the disconnect callback even on manual disconnects; with
        auto_reconnect=True that spawns an uncancelled reconnect task which
        can re-establish the link while shutdown is tearing the loop down,
        leaving a zombie ACL link (device then stops advertising).
        """
        try:
            mc.connection_manager.auto_reconnect = False
        except Exception:
            pass

    async def _bootstrap(self, mc):
        self._load_history()
        await self._fetch_device_data(mc)
        self._subscribe(mc)
        try:
            await mc.start_auto_message_fetching()
        except Exception as exc:
            log.warning("auto message fetching unavailable: %r", exc)

    def _load_history(self):
        try:
            data = self._history.load()
        except Exception as exc:
            log.warning("history load failed: %r", exc)
            return
        if data:
            self.history_loaded.emit(data)

    def _history_add(self, chat_key, direction, ts, text,
                     snr=None, rssi=None, status=None, sender=None,
                     sender_ts=None, msg_hash=None, path=None):
        """Persist one message; a broken history store must not break chat.
        Returns the row id (None when the store is broken)."""
        try:
            return self._history.add(chat_key, direction, ts, text,
                                     snr=snr, rssi=rssi, status=status,
                                     sender=sender, sender_ts=sender_ts,
                                     msg_hash=msg_hash, path=path)
        except Exception as exc:
            log.warning("history write failed: %r", exc)
            return None

    def _dst_history_key(self, dst, ref):
        if ref:
            return ref
        if isinstance(dst, dict):
            dst = dst.get("public_key", "")
        return f"dm:{str(dst)[:6]}"

    async def _fetch_device_data(self, mc):
        max_channels = 16
        try:
            ev = await mc.commands.send_device_query()
            if ev is not None and ev.type == EventType.DEVICE_INFO:
                info = _clean(ev.payload)
                info.pop("ble_pin", None)
                max_channels = int(info.get("max_channels") or 16)
                self.device_info.emit(info)
        except Exception as exc:
            log.warning("device query failed: %r", exc)
        try:
            ev = await mc.commands.get_bat()
            if ev is not None and ev.type == EventType.BATTERY:
                self.battery.emit(_clean(ev.payload))
        except Exception as exc:
            log.warning("battery query failed: %r", exc)
        try:
            ev = await mc.commands.get_time()
            if ev is not None and ev.type == EventType.CURRENT_TIME:
                self.device_time.emit(int(ev.payload.get("time", 0)))
        except Exception as exc:
            log.warning("time query failed: %r", exc)

        channels = []
        for idx in range(min(max_channels, 64)):
            try:
                ev = await mc.commands.get_channel(idx)
            except Exception:
                break
            if ev is None or ev.type != EventType.CHANNEL_INFO:
                break
            chan = _clean(ev.payload)
            chan.pop("channel_secret", None)
            name = str(chan.get("channel_name") or "").strip()
            if name:
                cidx = chan.get("channel_idx", idx)
                self._channel_names[cidx] = name
                self._channel_idx_by_name[name] = cidx
            channels.append(chan)
        self.channels_loaded.emit(channels)

        try:
            ev = await mc.commands.get_contacts(timeout=10)
        except Exception as exc:
            self.status_message.emit(f"contacts fetch failed: {exc}")
            return
        if ev is not None and ev.type == EventType.CONTACTS and isinstance(ev.payload, dict):
            self.contacts_loaded.emit(self._remember_contacts(ev.payload))

    # ------------------------------------------------------------------ #
    # stats + RF check
    # ------------------------------------------------------------------ #
    async def _stats_snapshot(self, mc):
        snap = {}
        for kind, getter_name, etype in _STATS_KINDS:
            try:
                ev = await getattr(mc.commands, getter_name)()
                if ev is not None and ev.type == etype:
                    snap[kind] = _clean(ev.payload)
            except Exception as exc:
                log.warning("stats %s failed: %r", kind, exc)
        return snap

    async def _fetch_stats(self, mc):
        snap = await self._stats_snapshot(mc)
        if snap:
            self.stats_updated.emit(snap)

    async def _sleep_poll(self, cancel, total, label, progress=None):
        """Sleep in 1s chunks so a cancel request is honoured promptly."""
        progress = progress or self.rf_check_progress
        waited = 0.0
        while waited < total - 1e-9:
            if cancel.is_set():
                return
            step = min(1.0, total - waited)
            await asyncio.sleep(step)
            waited += step
            if not cancel.is_set():
                progress.emit(f"{label} … {waited:.0f}/{total:.0f}s")

    async def _do_rf_check(self, mc, channel_idx, text, listen_secs, reply_wait_secs):
        """Listen passively, send one test message, wait, and diff the counters."""
        cancel = self._rf_cancel
        events = []

        def _collect(name):
            def cb(ev):
                events.append((time.time(), name, _clean(ev.payload)))
            return cb

        subs = []
        sent_ok = False
        cancelled = False
        listen_events = 0
        try:
            for etype in _RF_CHECK_EVENTS:
                subs.append(mc.subscribe(etype, _collect(etype.name)))

            self.rf_check_progress.emit("snapshotting stats (T0) ...")
            t0 = await self._stats_snapshot(mc)

            self.rf_check_progress.emit(f"listening passively for {listen_secs:.0f}s ...")
            await self._sleep_poll(cancel, listen_secs, "listening")
            listen_events = len(events)
            cancelled = cancel.is_set()

            if not cancelled:
                self.rf_check_progress.emit(
                    f"sending test message on channel {channel_idx} ...")
                try:
                    ev = await mc.commands.send_chan_msg(channel_idx, text)
                    sent_ok = ev is not None and ev.type != EventType.ERROR
                except Exception as exc:
                    log.warning("rf check: send failed: %r", exc)
                if sent_ok:
                    self._log_tx("TX chan",
                                 f"{self._channel_label(channel_idx)}: {self._clip_text(text)}")
                    self.rf_check_progress.emit(f"waiting {reply_wait_secs:.0f}s for replies ...")
                    await self._sleep_poll(cancel, reply_wait_secs, "waiting")
                else:
                    self.rf_check_progress.emit("test send was not accepted; skipping reply wait")
            cancelled = cancelled or cancel.is_set()

            self.rf_check_progress.emit("snapshotting stats (T1) ...")
            t1 = await self._stats_snapshot(mc)

            self.rf_check_result.emit({
                "t0": t0, "t1": t1, "deltas": _diff_stats(t0, t1),
                "events": events, "listen_events": listen_events,
                "sent_ok": sent_ok, "cancelled": cancelled,
                "channel": channel_idx, "text": text,
                "listen_secs": listen_secs, "reply_wait_secs": reply_wait_secs,
            })
            self.rf_check_progress.emit("cancelled" if cancelled else "RF check done")
        except Exception as exc:
            log.warning("rf check failed: %r", exc)
            self.rf_check_result.emit({"error": str(exc)})
            self.rf_check_progress.emit(f"RF check failed: {exc}")
        finally:
            for sub in subs:
                try:
                    sub.unsubscribe()
                except Exception:
                    pass
            self._rf_running = False

    # ------------------------------------------------------------------ #
    # node probes (Tools page)
    # ------------------------------------------------------------------ #
    _DISCOVER_WAIT_SECS = 12.0
    _STATUS_MIN_WAIT_SECS = 6.0
    _CLI_REPLY_WAIT_SECS = 15.0

    async def _do_probe(self, mc, contact, kind):
        cancel = self._probe_cancel
        pubkey = str(contact.get("public_key") or "")
        try:
            ctype = int(contact.get("type") or 0)
        except (TypeError, ValueError):
            ctype = 0
        name = str(contact.get("adv_name") or "").strip() or (pubkey[:12] or "?")
        try:
            if not kind or kind == "auto":
                kind = {2: "discover", 4: "status"}.get(ctype, "dm_ack")
            if kind == "dm_ack":
                result = await self._probe_dm_ack(mc, cancel, pubkey, name)
            elif kind == "discover":
                result = await self._probe_discover(mc, cancel, pubkey, ctype, name)
            elif kind == "status":
                result = await self._probe_status(mc, cancel, pubkey, name)
            else:
                result = {"error": f"unknown probe kind {kind!r}"}
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("probe failed: %r", exc)
            result = {"error": str(exc)}
        finally:
            self._probe_running = False
        if cancel.is_set():
            self.probe_progress.emit("probe cancelled")
            self.probe_result.emit({"error": "cancelled", "cancelled": True,
                                    "kind": kind, "target": name})
            return
        result.setdefault("kind", kind)
        result.setdefault("target", name)
        self.probe_result.emit(result)
        self.probe_progress.emit(
            ("probe failed: " + str(result["error"])) if result.get("error")
            else "probe done")

    async def _probe_dm_ack(self, mc, cancel, pubkey, name):
        self.probe_progress.emit(f"DM ping to {name} ...")
        acks = []

        def _on_ack(ev):
            payload = ev.payload if isinstance(ev.payload, dict) else {}
            acks.append((str(payload.get("code", "")), payload.get("trip_time")))

        sub = mc.subscribe(EventType.ACK, _on_ack)
        try:
            # Direct attempts only: flood_after == max_attempts keeps the
            # flood fallback (and its reset_path side effect) out of a
            # reachability probe.
            ev = await mc.commands.send_msg_with_retry(
                pubkey, "ping", max_attempts=2, flood_after=2)
        finally:
            sub.unsubscribe()
        self._log_tx("TX DM", f"ping probe to {name}")
        if ev is None:
            return {"ok": False, "detail": "no ACK within timeout"}
        expected_raw = (ev.payload or {}).get("expected_ack", "")
        expected = (expected_raw.hex()
                    if isinstance(expected_raw, (bytes, bytearray))
                    else str(expected_raw))
        trip = next((t for code, t in acks
                     if code == expected and isinstance(t, (int, float))), None)
        detail = f"ACK received (code {expected[:8]}…)"
        if trip is not None:
            detail += f", trip {int(trip)} ms"
        return {"ok": True, "detail": detail, "trip_ms": trip}

    async def _probe_discover(self, mc, cancel, pubkey, ctype, name):
        self.probe_progress.emit(f"node-discover ping to {name} ...")
        # NODE_DISCOVER_REQ is answered by the repeater and sensor roles; a
        # forced probe against chat/room targets stays honest and reports
        # nothing instead of silently switching strategy.
        filter_bit = (1 << ctype) if ctype in (1, 2, 3, 4) else (1 << 2)
        res = await mc.commands.send_node_discover_req(filter=filter_bit)
        if res is None or res.type == EventType.ERROR:
            return {"ok": False, "detail": "device rejected the discover request"}
        tag = int((res.payload or {}).get("tag") or 0)
        tag_hex = tag.to_bytes(4, "little").hex()
        prefix8 = pubkey[:8].lower()

        responses = []

        def _collect(ev):
            payload = ev.payload if isinstance(ev.payload, dict) else {}
            responses.append(_clean(payload))

        sub = mc.subscribe(EventType.DISCOVER_RESPONSE, _collect)
        try:
            waited = 0.0
            while waited < self._DISCOVER_WAIT_SECS and not cancel.is_set():
                await asyncio.sleep(0.5)
                waited += 0.5
        finally:
            sub.unsubscribe()

        mine = [r for r in responses
                if str(r.get("tag", "")).lower() == tag_hex]
        target = next((r for r in mine
                       if str(r.get("pubkey", "")).lower().startswith(prefix8)),
                      None)
        others = [r for r in mine if r is not target]

        def _label(r):
            pk = str(r.get("pubkey", "")).lower()
            return (self._name_for_key_prefix(pk[:12])
                    or self._name_for_key_prefix(pk[:6]) or pk[:12])

        result = {"target_snr": None, "others": []}
        snr = target.get("SNR_in") if target is not None else None
        if target is not None:
            if isinstance(snr, (int, float)):
                result["target_snr"] = snr
            result["ok"] = True
            result["detail"] = (f"responded — inbound SNR {snr:.1f} dB"
                                if isinstance(snr, (int, float))
                                else "responded")
        else:
            result["ok"] = False
            result["detail"] = ("no response matched this node (each node "
                                "rate-limits discover replies to 4 per 2 min; "
                                "hidden or forwarding-disabled nodes stay silent)")
        result["others"] = [
            {"name": _label(r),
             "snr": r.get("SNR_in") if isinstance(r.get("SNR_in"), (int, float))
                   else None}
            for r in others]
        return result

    async def _probe_status(self, mc, cancel, pubkey, name):
        self.probe_progress.emit(f"status request to {name} ...")
        res = await mc.commands.send_binary_req(pubkey, BinaryReqType.STATUS)
        if res is None or res.type == EventType.ERROR:
            return {"ok": False, "detail": "device rejected the status request"}
        suggested = (res.payload or {}).get("suggested_timeout")
        try:
            wait_secs = max(float(suggested) / 800.0, self._STATUS_MIN_WAIT_SECS)
        except (TypeError, ValueError):
            wait_secs = self._STATUS_MIN_WAIT_SECS

        replies = []

        def _collect(ev):
            replies.append(_clean(ev.payload))

        # Match on pubkey_prefix, which both STATUS_RESPONSE decode paths
        # carry; the library's req_status_sync filters on a "tag" attribute
        # that the push path does not set.
        sub = mc.subscribe(EventType.STATUS_RESPONSE, _collect,
                           attribute_filters={"pubkey_prefix": pubkey[:12].lower()})
        try:
            waited = 0.0
            while (waited < wait_secs and not replies and not cancel.is_set()):
                await asyncio.sleep(0.5)
                waited += 0.5
        finally:
            sub.unsubscribe()

        if not replies:
            return {"ok": False, "detail": "no status reply within timeout"}
        return {"ok": True, "detail": "status reply received",
                "status": replies[0]}

    # ------------------------------------------------------------------ #
    # CLI console (Tools page)
    # ------------------------------------------------------------------ #
    def _cli_entry(self, target, kind, text):
        self.cli_output.emit({"ts": time.time(), "target": target,
                              "kind": kind, "text": text})

    async def _do_local_cli(self, mc, cmd):
        self._cli_entry("local", "cmd", cmd)
        try:
            ev = await asyncio.wait_for(
                mc.commands.run_cli_command(cmd), timeout=15)
        except asyncio.TimeoutError:
            self._cli_entry("local", "error", "no reply (timeout)")
            return
        except Exception as exc:
            log.warning("local CLI failed: %r", exc)
            self._cli_entry("local", "error", str(exc))
            return
        if ev is None or ev.type == EventType.ERROR:
            detail = _clean(ev.payload) if ev is not None else {}
            text = detail.get("reason") if isinstance(detail, dict) else str(detail)
            self._cli_entry("local", "error", str(text or "command failed"))
            return
        payload = ev.payload if isinstance(ev.payload, dict) else {}
        self._cli_entry("local", "reply", str(payload.get("text", "")))

    async def _do_remote_cli(self, mc, contact, cmd):
        pubkey = str(contact.get("public_key") or "")
        prefix12 = pubkey[:12].lower()
        try:
            ctype = int(contact.get("type") or 0)
        except (TypeError, ValueError):
            ctype = 0
        name = str(contact.get("adv_name") or "").strip() or (pubkey[:12] or "?")
        self._cli_entry(name, "cmd", cmd)
        try:
            ev = await mc.commands.send_cmd(pubkey, cmd, dst_type=ctype or None)
        except Exception as exc:
            log.warning("remote CLI send failed: %r", exc)
            self._cli_entry(name, "error", str(exc))
            return
        if ev is None or ev.type == EventType.ERROR:
            detail = _clean(ev.payload) if ev is not None else {}
            text = detail.get("reason") if isinstance(detail, dict) else str(detail)
            self._cli_entry(name, "error", str(text or "command was not accepted"))
            return
        self._log_tx("TX CLI", f"to {name}: {self._clip_text(cmd)}")

        # The target's CLI answer comes back as a TXT_MSG carrying a CLI
        # type byte; only replies from the target prefix count.
        replies = []

        def _collect(ev):
            payload = ev.payload if isinstance(ev.payload, dict) else {}
            if (str(payload.get("pubkey_prefix", "")).lower() == prefix12
                    and payload.get("txt_type") in (1, 3)):
                replies.append(str(payload.get("text", "")))

        sub = mc.subscribe(EventType.CONTACT_MSG_RECV, _collect)
        try:
            waited = 0.0
            quiet = 0.0
            while waited < self._CLI_REPLY_WAIT_SECS:
                await asyncio.sleep(0.5)
                waited += 0.5
                if replies:
                    quiet += 0.5
                    if quiet >= 2.0:
                        break
        finally:
            sub.unsubscribe()

        if not replies:
            self._cli_entry(name, "system",
                            "no reply — the node only answers CLI from its "
                            "admin list, and commands its firmware does not "
                            "handle stay silent instead of answering")
            return
        for text in replies:
            self._cli_entry(name, "reply", text)

    def _subscribe(self, mc):
        mc.subscribe(EventType.SELF_INFO, self._on_self_info)
        mc.subscribe(EventType.DEVICE_INFO, self._on_device_info)
        mc.subscribe(EventType.BATTERY, self._on_battery)
        mc.subscribe(EventType.CONTACTS, self._on_contacts)
        mc.subscribe(EventType.CONTACT_MSG_RECV, self._on_contact_message)
        mc.subscribe(EventType.CHANNEL_MSG_RECV, self._on_channel_message)
        mc.subscribe(EventType.RX_LOG_DATA, self._on_rx_log_data)
        mc.subscribe(EventType.ACK, self._on_ack)
        mc.subscribe(EventType.CONNECTED, self._on_connected)
        mc.subscribe(EventType.DISCONNECTED, self._on_disconnected)
        for etype in _PACKET_LOG_EVENTS:
            mc.subscribe(etype, self._on_packet_log_event)

    # ------------------------------------------------------------------ #
    # packet log
    # ------------------------------------------------------------------ #
    def _remember_contacts(self, payload):
        """Clean a CONTACTS payload, caching pubkey->adv_name for the log."""
        cleaned = {}
        if isinstance(payload, dict):
            cleaned = {k: _clean(v) for k, v in payload.items()}
            for key, contact in cleaned.items():
                name = str(contact.get("adv_name") or "").strip()
                if name:
                    self._contact_names[key] = name
        self._contacts = cleaned
        return cleaned

    def _name_for_key_prefix(self, prefix):
        for key, name in self._contact_names.items():
            if key.startswith(prefix):
                return name
        return None

    def _sender_name(self, msg):
        """Best-effort display name for a channel message's sender."""
        name = str(msg.get("adv_name") or "").strip()
        if name:
            return name
        for field in ("pubkey_prefix", "pubkey", "public_key"):
            value = str(msg.get(field) or "")
            if value:
                return self._name_for_key_prefix(value[:12]) or value[:6]
        return ""

    def _is_our_post(self, text):
        """Whether a received channel frame can be an echo of our send.
        The firmware stamps the sending node's name ("<name>: ") onto
        every channel post, so the prefix is the source-node signal: a
        frame carrying another node's name is never our echo, even when
        the body matches.  Without our name (SELF_INFO not seen) or
        without a recognizable prefix (legacy firmware), text decides
        alone."""
        if not self._self_name:
            return True
        name = self._self_name.strip().lower()
        if text.lower().startswith(name + ":"):
            return True  # the firmware-stamped prefix of our own name
        src_name, _ = split_name_prefix(text)
        if src_name is None:
            return True  # no recognizable prefix: cannot rule us out
        return src_name.strip().lower() == name

    @staticmethod
    def _echo_text_matches(received, sent):
        """The sent text stays the correlation key once the source node
        matched: accept the raw text (no prefix on the wire) or the
        prefix-stripped body — the firmware's "<name>: " prefix leaves a
        leading space in it, while sent text is stripped at input."""
        _, body = split_name_prefix(received)
        return received == sent or body.strip() == sent

    def _match_pending_echo(self, key, text):
        """Match a received channel frame to one of our recent sends.
        Candidates come from the persisted outgoing rows — so echoes keep
        matching across GUI restarts — within the eligibility window,
        oldest unmatched first; retransmissions of one send accumulate
        on the row they matched."""
        if not self._is_our_post(text):
            return None
        now = int(time.time())
        try:
            candidates = self._history.sent_candidates(key,
                                                       now - _ECHO_WINDOW_S)
        except Exception as exc:
            log.warning("echo candidate lookup failed: %r", exc)
            return None
        for cand in candidates:
            if self._echo_text_matches(text, cand["text"]):
                return cand
        return None

    def _record_channel_echo(self, idx, text, snr, rssi, path,
                             path_hash_size=None, sender_ts=None):
        """One received frame that may be an echo of our send on channel
        idx: record it on the persisted outgoing row and emit the full
        echo list so the chat page can enrich the sent bubble."""
        key = f"chan:{idx}"
        cand = self._match_pending_echo(key, text)
        if cand is None:
            return False
        row_id = cand["id"]
        echo_path = _format_path(path, path_hash_size)
        try:
            self._history.add_echo(row_id, int(time.time()), snr=snr,
                                   rssi=rssi, path=echo_path)
            if sender_ts and not cand.get("sender_ts"):
                self._history.update_correlation(
                    row_id, int(sender_ts), _msg_hash(sender_ts, text))
            # the UI promotes the bubble on the first echo; keep the row
            # in step so the badge and status survive a restart
            self._history.update_status(row_id, "delivered")
            echoes = self._history.echoes_for(row_id)
        except Exception as exc:
            log.warning("echo record failed: %r", exc)
            return False
        # the chat page targets the bubble by row id, falling back to the
        # SENT text (the frame's text carries the firmware's name prefix)
        self.channel_echo.emit({"key": key, "channel_idx": idx,
                                "row_id": row_id, "text": cand["text"],
                                "ts": cand["ts"], "echoes": echoes})
        return True

    def _on_rx_log_data(self, ev):
        """RF log push (0x88): every packet the radio hears over the air,
        emitted before the firmware's dedup drops retransmissions of our
        own sends (TX packets are marked seen), so this is the path by
        which an echo of our send actually reaches the client."""
        payload = ev.payload if isinstance(ev.payload, dict) else {}
        text = payload.get("message")  # decrypted channel text; set only
        if not text:                   # for known, decryptable channels
            log.debug("rx log frame without decrypted text: %s",
                      payload.get("payload_typename") or "?")
            return
        idx = self._channel_idx_by_name.get(
            str(payload.get("chan_name") or "").strip())
        if idx is None:
            log.debug("rx log frame on unknown channel: %r",
                      payload.get("chan_name"))
            return
        self._record_channel_echo(idx, str(text), payload.get("snr"),
                                  payload.get("rssi"), payload.get("path"),
                                  payload.get("path_hash_size"),
                                  sender_ts=payload.get("sender_timestamp"))

    def _log_tx(self, kind, text):
        """Emit one TX packet-log entry, called once a send is accepted."""
        self.packet_log.emit({"ts": time.time(), "kind": kind, "text": text})

    def _channel_label(self, idx):
        name = self._channel_names.get(idx)
        return f"#{idx} {name}" if name else f"#{idx}"

    def _tx_destination_name(self, dst):
        """Best-effort display name for a DM destination (contact dict or key)."""
        if isinstance(dst, dict):
            name = str(dst.get("adv_name") or "").strip()
            if name:
                return name
            key = str(dst.get("public_key") or "")
        else:
            key = str(dst or "")
        key = key.strip()
        if not key:
            return "?"
        return self._name_for_key_prefix(key[:12]) or key[:12]

    def _on_packet_log_event(self, ev):
        entry = self._packet_event_entry(ev)
        if entry is not None:
            self.packet_log.emit(entry)

    def _packet_event_entry(self, ev):
        """Summarize one mesh event as a {"ts", "kind", "text"} log entry."""
        ts = time.time()
        payload = ev.payload if isinstance(ev.payload, dict) else {}
        etype = ev.type
        if etype == EventType.CONTACT_MSG_RECV:
            prefix = str(payload.get("pubkey_prefix", ""))
            who = self._name_for_key_prefix(prefix) or prefix
            return {"ts": ts, "kind": "RX DM", "text":
                    f"{who}: {self._clip_text(payload.get('text'))}"
                    + self._link_extra(payload)}
        if etype == EventType.CHANNEL_MSG_RECV:
            idx = payload.get("channel_idx")
            name = self._channel_names.get(idx)
            label = f"#{idx} {name}" if name else f"#{idx}"
            return {"ts": ts, "kind": "RX chan", "text":
                    f"{label}: {self._clip_text(payload.get('text'))}"
                    + self._link_extra(payload)}
        if etype in (EventType.ADVERTISEMENT, EventType.PATH_UPDATE):
            key = str(payload.get("public_key", ""))
            name = self._contact_names.get(key)
            who = f"{name} " if name else ""
            if etype == EventType.ADVERTISEMENT:
                return {"ts": ts, "kind": "RX advert",
                        "text": f"{who}{key[:12]}…".strip()}
            return {"ts": ts, "kind": "RX path",
                    "text": f"from {who}{key[:12]}…".strip()}
        if etype == EventType.NEW_CONTACT:
            name = str(payload.get("adv_name") or "").strip()
            key = str(payload.get("public_key", ""))
            return {"ts": ts, "kind": "RX contact",
                    "text": f"{name} ({key[:12]}…)"}
        if etype == EventType.ACK:
            code = str(payload.get("code", ""))
            text = f"ack {code}" if code else "ack"
            trip = payload.get("trip_time")
            if isinstance(trip, (int, float)):
                text += f" · trip {int(trip)} ms"
            return {"ts": ts, "kind": "RX ACK", "text": text}
        if etype == EventType.MESSAGES_WAITING:
            return {"ts": ts, "kind": "RX sync", "text": "messages waiting"}
        if etype == EventType.RAW_DATA:
            return {"ts": ts, "kind": "RX raw",
                    "text": self._link_extra(payload) or "raw frame"}
        if etype == EventType.RX_LOG_DATA:
            # the 0x88 RF log: every packet the radio hears over the air,
            # including retransmissions of our own sends
            idx = self._channel_idx_by_name.get(
                str(payload.get("chan_name") or "").strip())
            text = payload.get("message")  # decrypted channel text
            if text:
                body = (f"{self._channel_label(idx)}: "
                        if idx is not None else "")
                body += self._clip_text(text)
            else:
                bits = [str(payload.get("payload_typename") or "?")]
                hops = payload.get("path_len")
                if isinstance(hops, int):
                    bits.append(f"{hops} hop" + ("s" if hops != 1 else ""))
                body = " ".join(bits)
            return {"ts": ts, "kind": "RX log",
                    "text": body + self._link_extra(payload)}
        return None

    @staticmethod
    def _clip_text(value, limit=_LOG_TEXT_CLIP):
        text = " ".join(str(value or "").split())
        if not text:
            return "(empty)"
        return text[:limit] + ("…" if len(text) > limit else "")

    @staticmethod
    def _link_extra(payload):
        """RSSI/SNR suffix when the payload carries link quality."""
        bits = []
        # message events carry SNR/RSSI, the 0x88 log lowercase snr/rssi
        snr = payload.get("SNR", payload.get("snr"))
        if isinstance(snr, (int, float)):
            bits.append(f"SNR {snr:.1f}")
        rssi = payload.get("RSSI", payload.get("rssi"))
        if isinstance(rssi, (int, float)):
            bits.append(f"{rssi} dBm")
        return f"  [{', '.join(bits)}]" if bits else ""

    async def _send_private(self, dst, text, ref=""):
        mc = self._mc
        if mc is None:
            self.command_result.emit("send message", False, "not connected")
            self.send_outcome.emit(ref, False, "not connected")
            return
        try:
            ev = await mc.commands.send_msg(dst, text)
        except Exception as exc:
            self.command_result.emit("send message", False, str(exc))
            self.send_outcome.emit(ref, False, str(exc))
            self._history_add(self._dst_history_key(dst, ref), "out",
                              int(time.time()), text, status="failed")
            return
        if ev is not None and ev.type == EventType.ERROR:
            detail = str(_clean(ev.payload))
            self.command_result.emit("send message", False, detail)
            self.send_outcome.emit(ref, False, detail)
            self._history_add(self._dst_history_key(dst, ref), "out",
                              int(time.time()), text, status="failed")
        else:
            self._log_tx("TX DM",
                         f"to {self._tx_destination_name(dst)}: {self._clip_text(text)}")
            self.command_result.emit("send message", True, "handed to radio")
            self.send_outcome.emit(ref, True, "handed to radio")
            key = self._dst_history_key(dst, ref)
            row_id = self._history_add(key, "out",
                                       int(time.time()), text, status="sent")
            if row_id is not None:
                self.message_stored.emit(ref or key, row_id)

    async def _send_channel(self, chan_idx, text, ref=""):
        mc = self._mc
        if mc is None:
            self.command_result.emit("send message", False, "not connected")
            self.send_outcome.emit(ref, False, "not connected")
            return
        try:
            ev = await mc.commands.send_chan_msg(chan_idx, text)
        except Exception as exc:
            self.command_result.emit("send message", False, str(exc))
            self.send_outcome.emit(ref, False, str(exc))
            self._history_add(ref or f"chan:{chan_idx}", "out",
                              int(time.time()), text, status="failed")
            return
        if ev is not None and ev.type == EventType.ERROR:
            detail = str(_clean(ev.payload))
            self.command_result.emit("send message", False, detail)
            self.send_outcome.emit(ref, False, detail)
            self._history_add(ref or f"chan:{chan_idx}", "out",
                              int(time.time()), text, status="failed")
        else:
            self._log_tx("TX chan",
                         f"{self._channel_label(chan_idx)}: {self._clip_text(text)}")
            self.command_result.emit("send message", True, "handed to radio")
            self.send_outcome.emit(ref, True, "handed to radio")
            key = ref or f"chan:{chan_idx}"
            row_id = self._history_add(key, "out",
                                       int(time.time()), text, status="sent")
            if row_id is not None:
                self.message_stored.emit(key, row_id)

    def _run_command(self, label, coro_factory):
        mc = self._mc
        if mc is None:
            self.command_result.emit(label, False, "not connected")
            return
        self._schedule(self._command(label, mc, coro_factory))

    async def _command(self, label, mc, coro_factory):
        try:
            ev = await coro_factory(mc)
        except Exception as exc:
            self.command_result.emit(label, False, str(exc))
            return
        if ev is None:
            self.command_result.emit(label, True, "sent")
            return
        if ev.type == EventType.ERROR:
            payload = ev.payload
            if isinstance(payload, dict):
                detail = payload.get("reason") or payload.get("code_string") or str(payload)
            else:
                detail = str(payload)
            self.command_result.emit(label, False, str(detail))
        else:
            self.command_result.emit(label, True, ev.type.name)

    # ------------------------------------------------------------------ #
    # event callbacks (asyncio loop thread -> Qt signals)
    # ------------------------------------------------------------------ #
    def _on_self_info(self, ev):
        if isinstance(ev.payload, dict):
            self._self_name = str(ev.payload.get("name") or "").strip()
            self.self_info.emit(dict(ev.payload))

    def _on_device_info(self, ev):
        if isinstance(ev.payload, dict):
            info = _clean(ev.payload)
            info.pop("ble_pin", None)
            self.device_info.emit(info)

    def _on_battery(self, ev):
        if isinstance(ev.payload, dict):
            self.battery.emit(dict(ev.payload))

    def _on_contacts(self, ev):
        if isinstance(ev.payload, dict):
            self.contacts_loaded.emit(self._remember_contacts(ev.payload))

    def _on_contact_message(self, ev):
        msg = _clean(ev.payload)
        msg["direction"] = "in"
        prefix = str(msg.get("pubkey_prefix", ""))[:6]
        if not prefix:
            self.contact_message.emit(msg)
            return
        key = f"dm:{prefix}"
        sender_ts = msg.get("sender_timestamp")
        msg_hash = _msg_hash(sender_ts, msg.get("text", ""))
        if self._msg_hash_exists(key, msg_hash):
            return  # redelivery of a message we already persisted
        self.contact_message.emit(msg)
        self._history_add(key, "in", sender_ts or time.time(),
                          msg.get("text", ""), snr=msg.get("SNR"),
                          rssi=msg.get("RSSI"), sender_ts=sender_ts,
                          msg_hash=msg_hash)

    def _on_channel_message(self, ev):
        msg = _clean(ev.payload)
        msg["direction"] = "in"
        idx = msg.get("channel_idx")
        if idx is not None:
            mode = msg.get("path_hash_mode")
            hash_size = (mode + 1) if isinstance(mode, int) and mode >= 0 else None
            if self._record_channel_echo(idx, str(msg.get("text", "")),
                                         msg.get("SNR"), msg.get("RSSI"),
                                         msg.get("path"), hash_size,
                                         sender_ts=msg.get("sender_timestamp")):
                return
        text = str(msg.get("text", ""))
        # the firmware stamps the sender's node name onto every channel
        # post; persist it so the chat page keeps the colored name across
        # restarts without re-parsing the text
        sender_name, _ = split_name_prefix(text)
        sender = sender_name or self._sender_name(msg)
        if sender:
            msg["sender"] = sender
        if idx is None:
            self.channel_message.emit(msg)
            return
        key = f"chan:{idx}"
        sender_ts = msg.get("sender_timestamp")
        msg_hash = _msg_hash(sender_ts, text)
        if self._msg_hash_exists(key, msg_hash):
            return  # redelivery of a message we already persisted
        self.channel_message.emit(msg)
        self._history_add(key, "in", sender_ts or time.time(), text,
                          snr=msg.get("SNR"), rssi=msg.get("RSSI"),
                          sender=sender or None, sender_ts=sender_ts,
                          msg_hash=msg_hash, path=msg.get("path"))

    def _msg_hash_exists(self, chat_key, msg_hash):
        """Dedup guard for redelivered frames; a broken store never blocks
        a message from showing."""
        if not msg_hash:
            return False
        try:
            return self._history.find_by_msg_hash(chat_key, msg_hash) is not None
        except Exception as exc:
            log.warning("history dedup lookup failed: %r", exc)
            return False

    def _on_ack(self, ev):
        self.send_ack.emit({
            "kind": "ack",
            "payload": _clean(ev.payload),
            "attributes": dict(ev.attributes),
        })
        self._history_mark_delivered()

    def _history_mark_delivered(self):
        try:
            self._history.mark_delivered()
        except Exception as exc:
            log.warning("history ack update failed: %r", exc)

    def _on_connected(self, ev):
        self._connected = True
        self.connection_changed.emit(True)
        self.status_message.emit("reconnected")

    def _on_disconnected(self, ev):
        reason = ev.payload.get("reason") if isinstance(ev.payload, dict) else str(ev.payload)
        if reason == "manual_disconnect":
            return
        self._connected = False
        self.connection_changed.emit(False)
        self.status_message.emit(f"link lost ({reason})")