"""Access to the FL Studio bridge script over the vendored PostFader SysEx client: ``read`` and ``write``.

``read`` can send only ``READ_COMMANDS``. ``write`` is a separate path that can send only
``WRITE_COMMANDS``, exactly once, and classifies every failure as ``refused`` (the bridge handler
provably did not change anything) or ``unknown``; it is meant to be called only by
``fl_studio.write.GuardedWriter``, which adds the guards, the latch and the receipts. The real
client (``fl_studio.bridge.client``, vendored from PostFader, see docs/VENDORED.md) is imported lazily and built
only on the first read, through ``get_client()``. Building it
opens no MIDI port: the port (and its ownership lock) is opened on the first call, when the client
selects a transport. The port is shared between fl_studio processes (one per MCP client): ``MidiBridge`` closes the
client (``BridgeClient.close`` -> ``_MidiTransport.close``: both mido ports and the ownership lock) after
``FL_BRIDGE_IDLE_RELEASE_S`` seconds (default 15, 0 = never) without a call and never while ``hold()`` is active;
the next call reconnects and pings again. A call that finds the port owned by another process (nothing sent) waits
and retries up to ``FL_BRIDGE_PORT_WAIT_S`` seconds (default 20, poll ``FL_BRIDGE_PORT_POLL_S``, default 1) before
PORT_OWNED. Do not run this beside the old PostFader provider.

No retry here, with ONE exception: the very first handshake ``ping`` of a connection is tried a second time
after ``FIRST_PING_RETRY_DELAY`` seconds when it fails with NOT_CONNECTED (a fresh process often meets a late
hello; seen live 13.11). Never for another command, never for a write, never more than once per call. The vendored client itself replays an idempotent read once after a dropped link
(``IDEMPOTENT_READ_COMMANDS``, one reconnect); every read in ``READ_COMMANDS`` is in that set.
"""
from __future__ import annotations

import contextlib
import importlib.util
import os
import re
import threading
import time
from typing import Any, Callable

# Subset of the bridge's READ_ONLY_COMMANDS (checked against the bridge source in tests).
READ_COMMANDS = frozenset({
    "ping", "project.info", "project.history", "arrangement.selection", "mixer.list", "mixer.track",
    "mixer.peaks", "channels.list", "channels.get", "patterns.list", "patterns.find_empty", "playlist.list", "playlist.get",
    "sequencer.get", "sequencer.step_get", "plugin.params", "plugin.scan_params", "plugin.preset_count", "plugin.presets",
    "plugin.current_preset", "plugin.pad_map", "creative.piano_roll_target", "channels.main_shuffle",
    "api.candidates",
    # added by the maintained fork of the bridge script (docs/VENDORED.md); EXTENSION_READ_COMMANDS below
    "api.inventory", "arrangement.markers", "general.main_shuffle_rec", "channel.swing_get", "channel.knobs", "mixer.inputs",
    "mixer.recording_file", "channel.rec_params",
    "channel.live", "patterns.groups", "playlist.performance", "mixer.event_info",
})

# Reads that exist only in the forked bridge script. A bridge still running the older (upstream-identical)
# installed copy refuses them at its dispatch gate; tools.fl_state turns that into BRIDGE_SCRIPT_OUTDATED.
EXTENSION_READ_COMMANDS = frozenset({"api.inventory", "arrangement.markers", "general.main_shuffle_rec",
                                     "channel.swing_get", "channel.knobs", "channels.get", "playlist.get",
                                     "sequencer.step_get", "mixer.inputs",
                                     "mixer.recording_file", "channel.rec_params",
                                     "channel.live", "patterns.groups", "playlist.performance",
                                     "mixer.event_info"})

# The 56 non-read bridge commands this package can send: the bridge's LEAN_WRITE_COMMANDS (54: the 45 of the
# upstream script plus pattern.clone, pattern.move, channel.swing and project.save of fork phase 2 and
# general.main_shuffle_set of 16.11.2026, mixer.set_slot_enabled, mixer.set_slot_mix, sequencer.step_set, arrangement.jump_to_marker), plus
# SESSION_CONTROL_COMMANDS (session.set_write_mode) and NAVIGATION_COMMANDS (creative.prepare_piano_roll, which the
# writer sends only with write mode ON, stricter than the bridge's own gate). Checked against the bridge source
# with ast in tests.
WRITE_COMMANDS = frozenset({
    'arrangement.add_markers', 'automation.record_value', 'channel.route_to_mixer',
    'channel.select', 'channel.set_identity', 'channel.set_mix', 'channel.set_pitch',
    'channel.set_solo', 'channel.trigger_note', 'channels.rerollLoopStarterLoop',
    'mixer.select_track', 'mixer.set_arm', 'mixer.set_color', 'mixer.set_eq', 'mixer.set_mute',
    'mixer.set_name', 'mixer.set_pan', 'mixer.set_send', 'mixer.set_send_level', 'mixer.set_solo',
    'mixer.set_stereo_separation', 'mixer.set_volume', 'mixer.set_volume_db', 'pattern.select',
    'pattern.set_identity', 'pattern.set_length', 'playlist.set_identity', 'playlist.set_state',
    'plugin.select_preset', 'plugin.set_param', 'plugin.set_param_display',
    'plugin.set_param_option', 'project.redo', 'project.save_new_version',
    'project.set_time_signature_numerator', 'project.undo', 'sequencer.set',
    'session.set_write_mode', 'transport.set_loop_mode', 'transport.set_metronome',
    'pattern.clone', 'pattern.move', 'channel.swing', 'project.save', 'creative.prepare_piano_roll',
    'general.main_shuffle_set', 'mixer.set_slot_enabled', 'mixer.set_slot_mix', 'sequencer.step_set',
    'arrangement.jump_to_marker', 'pattern.clear', 'ui.set_step_edit_mode',
    'mixer.set_eq_bandwidth', 'mixer.set_polarity',
    'mixer.set_swap_channels', 'mixer.set_slots_enabled',
    'channel.set_knob',
    'transport.set_playing', 'transport.set_precount', 'transport.set_wait_for_input', 'transport.arm_playing', 'transport.set_recording',
    'transport.set_song_position', 'transport.set_tempo', 'transport.stop',
    'project.set_time_signature_denominator', 'channel.set_rec_param', 'channel.quick_quantize',
    'pattern.burn_loop', 'mixer.set_track_input', 'ui.zoom', 'ui.window',
    'pattern.duplicate_data', 'playlist.set_mute_lock', 'playlist.trigger_live_clip',
    'playlist.select_tool', 'mixer.set_enabled', 'mixer.set_slot_color',
    'channel.show_editor',
    'ui.set_snap_mode', 'ui.hide_window', 'transport.set_playback_speed',
    'arrangement.live_selection', 'pattern.capture_played', 'channel.show_settings', 'ui.scroll_playlist',
    'mixer.load_preset', 'playlist.record_clip', 'playlist.edit_clips',
    'mixer.focus_editor', 'ui.snap_on_off', 'channel.graph_editor',
})

REFUSED, FAILED, UNKNOWN = "refused", "failed", "unknown"

# Client exception class name -> (code, outcome), first match along the exception's MRO order
# below wins. Matching by name keeps the client module out of the import path of error mapping.
_ERRORS = (
    ("MidiTransportOwnedError", "PORT_OWNED", REFUSED),             # nothing was sent
    ("BridgeStaleTargetError", "STALE_TARGET", REFUSED),            # the bridge handler did not run
    ("MidiWireProtocolMismatchError", "PROTOCOL_MISMATCH", REFUSED),
    ("BridgeResponseIdentityError", "IDENTITY_MISMATCH", UNKNOWN),  # reply cannot be attributed
    ("BridgeUnavailableError", "NOT_CONNECTED", FAILED),
    ("BridgeError", "BRIDGE_REJECTED", FAILED),                     # FL ran the handler and refused
    ("TimeoutError", "TIMEOUT", UNKNOWN),
    ("OSError", "TRANSPORT_ERROR", UNKNOWN),
)


class BridgeError(Exception):
    """A call produced no result. ``outcome``: "refused" (not executed), "failed" or "unknown".

    For writes only "refused" and "unknown" occur; ``details`` then carries ``proof`` (why the outcome
    was chosen) and, when the bridge sent them, ``mixer_outcome`` / ``parameter_outcome``.
    """

    def __init__(self, code: str, message: str, outcome: str, details: dict | None = None):
        self.code, self.message, self.outcome, self.details = code, message, outcome, details or {}
        super().__init__(f"{code}: {message}")


def bridge_importable() -> bool:
    """True when ``fl_studio.bridge.client`` can be found (without importing it)."""
    try:
        return importlib.util.find_spec("fl_studio.bridge.client") is not None
    except (ImportError, ValueError):
        return False


def _default_client() -> Any:
    from fl_studio.bridge.client import get_client  # lazy
    return get_client()


def _map_error(exc: BaseException) -> BridgeError:
    names = {cls.__name__ for cls in type(exc).__mro__}
    for name, code, outcome in _ERRORS:
        if name in names:
            return BridgeError(code, f"{type(exc).__name__}: {exc}", outcome)
    return BridgeError("UNEXPECTED_ERROR", f"{type(exc).__name__}: {exc}", UNKNOWN)


# Message fragment the bridge puts into the reply it builds in _dispatch while a project is loading,
# BEFORE any handler is called (device_UniversalBridge.py L6467-6472).
_GATE_LOADING = "FL Studio is loading a project; wait for loading to finish"


def _gate_refusal(message: str, command: str) -> str | None:
    """Why ``message`` proves a dispatch-level refusal (handler not called), or None.

    The client appends "<newline>available commands: ..." only when the reply carries ``available``, and
    the bridge sets that only in the write-mode gate and the unknown-command branch (L6483-6501), both
    before ``handler(args)`` runs (L6522).
    """
    if _GATE_LOADING in message:
        return "bridge _dispatch refused while a project was loading, before any handler (L6467)"
    if f"command {command!r} is prohibited" in message and "\navailable commands: " in message:
        return "bridge _dispatch write-mode gate refused the command before any handler (L6474-6489)"
    return None


def unknown_command_refusal(message: str, command: str) -> bool:
    """True only for the dispatch gate's text for a command the running script does not publish (never for the
    "project is loading" refusal, which says nothing about which script runs)."""
    return (_GATE_LOADING not in message and f"command {command!r} is prohibited" in message
            and "\navailable commands: " in message)


def _strict_zero(value: Any) -> bool:
    """True only for the int 0 (a bool, a float or None never counts)."""
    return type(value) is int and value == 0


def _bound_session(client: Any) -> str | None:
    peer = getattr(client, "_peer_identity", None)
    return peer[0] if isinstance(peer, tuple) and len(peer) == 2 and isinstance(peer[0], str) else None


def _typed_correlation(client: Any, outcome: dict, command: str, expected_session: str | None) -> str | None:
    """Why ``outcome`` is not provably THIS request's own typed evidence, or None when it is.

    The client already drops a structure whose command or request_id differs from the request (client.py
    ``_call_once``); it is checked again here so that a fake or a future client cannot weaken the proof.
    The structure must name this command, carry a strict-int request_id (equal to the client's last request id
    when the client exposes it) and, when a session is known, the same session in ``original_session``.
    """
    if outcome.get("command") != command:
        return "outcome names another command"
    request_id = outcome.get("request_id")
    if type(request_id) is not int:
        return "outcome carries no integer request_id"
    last = getattr(client, "_id", None)
    if type(last) is int and last != request_id:
        return "outcome belongs to another request"
    if expected_session is not None and outcome.get("original_session") != expected_session:
        return "outcome belongs to another session"
    return None


def _mixer_before_handler(outcome: dict) -> bool:
    """The bridge's explicit before-handler vocabulary (_MixerProgress.failure with started == 0, device script
    L3192-3200; mixer_failure.MixerOutcome.consistent): status 'refused', outcome 'not_executed', stage
    'before_handler', no handler step started and no yield completed. Exact int zeros; a bool is not an int."""
    return (outcome.get("status") == "refused" and outcome.get("outcome") == "not_executed"
            and outcome.get("stage") == "before_handler" and outcome.get("verified") is False
            and _strict_zero(outcome.get("handler_steps_started"))
            and _strict_zero(outcome.get("handler_yields_completed")))


def _parameter_before_setter(outcome: dict) -> bool:
    """ParameterOutcome (device script _ParameterProgress L3037) still at stage 'validation' with no setter and no
    restore call started (both strict ints). It proves no setter call, nothing more."""
    return (outcome.get("stage") == "validation" and outcome.get("verified") is False
            and _strict_zero(outcome.get("setter_calls_started"))
            and _strict_zero(outcome.get("restore_calls_started")))


def _group_refusal(text: str, command: str) -> str | None:
    """The one refusal from inside a handler that is a proof. ``_require_displayed_channel`` of our bridge script is the only place that
    makes this sentence, both handlers call it once, and up to there they have only read (the test suite holds the script to it)."""
    if command not in GROUP_COMMANDS:
        return None
    sentence = (r"(?:FL Studio rejected '%s': )?(?:ValueError: )?CHANNEL_NOT_IN_DISPLAYED_GROUP: channel \d+ is not in the channel group the Channel Rack "
                r"shows, and FL cannot select it there \(%s\); nothing was changed\. Show the group \"All\" in FL first" % ((re.escape(command),) * 2))
    return "the handler stopped at its check of the displayed channel group, before its first change" if re.fullmatch(sentence, text.strip()) else None


def _classify_write_error(client: Any, exc: BaseException, command: str,
                          expected_session: str | None = None) -> BridgeError:
    """Map a failed write call to a BridgeError; refused only when the handler provably changed nothing.

    This is the ONE place where a failed write may become "refused". Proofs, in order (client.py =
    fl_studio/bridge/client.py):
    * identity mismatch is always unknown (the reply cannot be attributed, L251);
    * request not transmitted: ``client._request_entered`` is exactly False after the call;
    * ``MidiTransportOwnedError`` and ``MidiWireProtocolMismatchError`` (nothing was sent);
    * ``BridgeStaleTargetError``: the client builds it only when the reply says ``handler_entered`` is False for
      this command and session;
    * a TYPED mixer proof: a ``mixer_outcome`` for this command, request and session whose status/outcome/stage
      are the bridge's explicit before-handler values (refused / not_executed / before_handler) with
      ``handler_steps_started == 0`` and ``handler_yields_completed == 0`` (strict ints);
    * a TYPED parameter proof: a ``parameter_outcome`` for this command, request and session at stage
      "validation" with ``setter_calls_started == 0`` and ``restore_calls_started == 0`` (strict ints): "no setter
      call", which is weaker than "handler not entered";
    * a dispatch-level text proof (``_gate_refusal``) when the reply carries no typed structure;
    * the exact sentence of the displayed-group check for the two commands that make it first (``_group_refusal``).
    Everything else, including every other ``ok:false`` from inside a handler (also a "precondition failed ... nothing was
    changed" text: the handler was entered and its own text is no proof), a malformed, missing or foreign typed
    structure, a timeout, a dropped link, is "unknown". ``expected_session`` is the session the caller guarded the
    write with; it defaults to the client's bound session.
    """
    names = {cls.__name__ for cls in type(exc).__mro__}
    message = f"{type(exc).__name__}: {exc}"[:2000]
    details: dict[str, Any] = {}
    mixer = getattr(exc, "mixer_outcome", None)
    parameter = getattr(exc, "parameter_outcome", None)
    if mixer:
        details["mixer_outcome"] = mixer
    if parameter:
        details["parameter_outcome"] = parameter
    session = expected_session if expected_session is not None else _bound_session(client)

    def made(code: str, outcome: str, proof: str) -> BridgeError:
        return BridgeError(code, message, outcome, dict(details, proof=proof))

    code = next((name_code for name, name_code, _ in _ERRORS if name in names), "UNEXPECTED_ERROR")
    if "BridgeResponseIdentityError" in names:
        return made("IDENTITY_MISMATCH", UNKNOWN, "the reply could not be attributed to the handshaken bridge")
    if getattr(client, "_request_entered", None) is False:
        return made(code, REFUSED, "the client never transmitted the request (_request_entered is False)")
    if "MidiTransportOwnedError" in names:
        return made("PORT_OWNED", REFUSED, "MIDI port owned by another process; the request was not sent")
    if "MidiWireProtocolMismatchError" in names:
        return made("PROTOCOL_MISMATCH", REFUSED, "protocol mismatch; the client sent no command")
    if "BridgeStaleTargetError" in names:
        return made("STALE_TARGET", REFUSED, "the client verified stale_target_session.handler_entered is false")
    if "BridgeUnavailableError" in names:
        return made("LINK_LOST", UNKNOWN, "the request may have been transmitted and was not replayed")
    if "BridgeError" in names:
        for kind, outcome, before_handler, proof in (
                ("mixer_outcome", mixer, _mixer_before_handler,
                 "mixer_outcome (typed): refused / not_executed / before_handler, 0 handler steps, 0 yields"),
                ("parameter_outcome", parameter, _parameter_before_setter,
                 "parameter_outcome (typed): stage validation, no setter call and no restore call "
                 "(the setter was not reached; this is not a statement about anything else)")):
            if not outcome:
                continue
            if not isinstance(outcome, dict):
                return made("BRIDGE_REJECTED", UNKNOWN, f"{kind} is malformed; no proof that nothing changed")
            problem = _typed_correlation(client, outcome, command, session)
            if problem:
                return made("BRIDGE_REJECTED", UNKNOWN, f"{kind}: {problem}; no proof that nothing changed")
            if before_handler(outcome):
                return made("BRIDGE_REJECTED", REFUSED, proof)
            return made("BRIDGE_REJECTED", UNKNOWN, f"{kind} says the handler was entered or its counters are not "
                                                    "exact zeros")
        gate = _gate_refusal(str(exc), command) or _group_refusal(str(exc), command)
        if gate:
            return made("BRIDGE_REJECTED", REFUSED, gate)
        return made("BRIDGE_REJECTED", UNKNOWN,
                    "the handler rejected the call and gave no typed proof that it changed nothing")
    return made(code, UNKNOWN, "transport failure after the request may have been sent")


GROUP_COMMANDS = frozenset({"channel.select", "creative.prepare_piano_roll"})
FIRST_PING_RETRY_DELAY = 3.0
DEFAULT_IDLE_RELEASE_S = 15.0
DEFAULT_PORT_WAIT_S = 20.0
DEFAULT_PORT_POLL_S = 1.0


def _env_float(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return value if value >= 0 else default


def _default_timer(interval: float, function: Callable[[], None]) -> Any:
    timer = threading.Timer(interval, function)
    timer.daemon = True  # never keeps the process alive
    return timer


def _is_port_owned(exc: BaseException) -> bool:
    return any(cls.__name__ == "MidiTransportOwnedError" for cls in type(exc).__mro__)


class MidiBridge:
    """Lazy, serialised access to the bridge. ``client_factory``, ``sleep``, ``clock`` and ``timer_factory`` are
    injectable for tests.

    The MIDI port is released after ``idle_release_s`` without a call (see the module docstring) and acquired again on
    the next call; ``hold()`` suspends the release for a multi-step operation.
    """

    def __init__(self, client_factory: Callable[[], Any] | None = None,
                 sleep: Callable[[float], None] | None = None, *,
                 idle_release_s: float | None = None, port_wait_s: float | None = None,
                 port_poll_s: float | None = None, clock: Callable[[], float] | None = None,
                 timer_factory: Callable[[float, Callable[[], None]], Any] | None = None):
        self._factory = client_factory or _default_client
        self._sleep = sleep or time.sleep
        self._clock = clock or time.monotonic
        self._idle_s = (_env_float("FL_BRIDGE_IDLE_RELEASE_S", DEFAULT_IDLE_RELEASE_S)
                        if idle_release_s is None else idle_release_s)
        self._port_wait_s = (_env_float("FL_BRIDGE_PORT_WAIT_S", DEFAULT_PORT_WAIT_S)
                             if port_wait_s is None else port_wait_s)
        self._port_poll_s = max(_env_float("FL_BRIDGE_PORT_POLL_S", DEFAULT_PORT_POLL_S)
                                if port_poll_s is None else port_poll_s, 0.001)
        self._timer_factory = timer_factory or _default_timer
        self._client: Any = None
        self._handshaken = False
        self._lock = threading.Lock()
        self._state = threading.Lock()   # guards _holds, _timer, _gen (never held across a bridge call)
        self._holds = 0
        self._timer: Any = None
        self._gen = 0

    # ------------------------------------------------------------ idle release
    @contextlib.contextmanager
    def hold(self):
        """Keep the port open while the block runs (re-entrant, any thread); idle release resumes after the outermost
        exit, counted from that moment."""
        with self._state:
            self._holds += 1
            self._cancel_timer()
        try:
            yield
        finally:
            with self._state:
                self._holds -= 1
                if self._holds == 0 and self._client is not None:
                    self._arm_timer()

    def _cancel_timer(self) -> None:  # call with self._state held
        self._gen += 1
        timer, self._timer = self._timer, None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:  # noqa: BLE001
                pass

    def _arm_timer(self) -> None:  # call with self._state held
        self._cancel_timer()
        if self._idle_s <= 0 or self._holds > 0:
            return
        gen = self._gen
        timer = self._timer_factory(self._idle_s, lambda: self._idle_expired(gen))
        try:
            timer.daemon = True
        except Exception:  # noqa: BLE001
            pass
        self._timer = timer
        timer.start()

    def _before_call(self) -> None:
        with self._state:
            self._cancel_timer()

    def _after_call(self) -> None:
        with self._state:
            if self._client is not None and self._holds == 0:
                self._arm_timer()

    def _idle_expired(self, gen: int) -> None:
        """Timer callback: close the client unless a call is in flight, a hold is active or the timer is stale."""
        if not self._lock.acquire(blocking=False):
            return   # a call is in flight; it re-arms when it completes
        try:
            with self._state:
                if gen != self._gen or self._holds > 0 or self._client is None:
                    return
                self._timer = None
            self._close_locked()
        finally:
            self._lock.release()

    def _close_locked(self) -> None:  # call with self._lock held
        client, self._client, self._handshaken = self._client, None, False
        if client is not None and hasattr(client, "close"):
            try:
                client.close()
            except Exception:  # noqa: BLE001 - closing is best effort
                pass

    # ------------------------------------------------------------ calls
    def _connect(self) -> Any:
        if self._client is None:
            try:
                self._client = self._factory()
            except ImportError as exc:
                raise BridgeError("BRIDGE_IMPORT_FAILED", f"{type(exc).__name__}: {exc}", REFUSED) from exc
            except Exception as exc:  # noqa: BLE001 - construction failures map like call failures
                raise _map_error(exc) from exc
        return self._client

    def _call_waiting(self, client: Any, command: str, args: dict) -> Any:
        """``client.call`` that, only when another process owns the port and nothing was sent, waits and retries for
        up to ``port_wait_s``. Any other failure, or a request that was entered, is raised at once. The raised
        exception carries ``_port_waited_s`` when it waited."""
        start = self._clock()
        while True:
            try:
                return client.call(command, **args)
            except Exception as exc:  # noqa: BLE001
                if not _is_port_owned(exc) or getattr(client, "_request_entered", None) is True:
                    raise
                waited = self._clock() - start
                if waited + self._port_poll_s > self._port_wait_s:
                    try:
                        exc._port_waited_s = waited  # type: ignore[attr-defined]
                    except Exception:  # noqa: BLE001
                        pass
                    raise
                self._sleep(self._port_poll_s)

    @staticmethod
    def _note_wait(error: BridgeError, exc: BaseException) -> BridgeError:
        waited = getattr(exc, "_port_waited_s", None)
        if waited is not None and waited > 0 and error.code == "PORT_OWNED":
            error.message += f" (waited {waited:.1f} s for the other process to release the port)"
            error.details["waited_s"] = round(waited, 1)
            error.args = (f"{error.code}: {error.message}",)
        return error

    def _send(self, client: Any, command: str, args: dict) -> Any:
        try:
            return self._call_waiting(client, command, args)
        except Exception as exc:  # noqa: BLE001
            self._handshaken = False  # a failed read means the identity must be bound again
            raise self._note_wait(_map_error(exc), exc) from exc

    def _handshake_ping(self, client: Any) -> Any:
        """The ping that binds the identity; the only call that is retried (once, only for NOT_CONNECTED)."""
        try:
            return self._send(client, "ping", {})
        except BridgeError as exc:
            if exc.code != "NOT_CONNECTED":
                raise
        self._sleep(FIRST_PING_RETRY_DELAY)
        return self._send(client, "ping", {})

    def read(self, command: str, args: dict | None = None) -> dict:
        """Send one read command; return ``{"result": ..., "session": {...}}`` or raise BridgeError.

        The first non-ping read of a connection is preceded by a ``ping`` so the client binds the
        bridge's session identity. After a project load the bridge refuses reads as STALE_TARGET
        until a ``ping`` (scope "connection") rebinds it.
        """
        if command not in READ_COMMANDS:
            raise BridgeError("COMMAND_NOT_ALLOWED", f"{command!r} is not a read command", REFUSED)
        args = dict(args or {})
        with self._lock:
            self._before_call()
            try:
                client = self._connect()
                ping = None
                if command != "ping" and not self._handshaken:
                    ping = self._handshake_ping(client)
                    self._handshaken = True
                if command == "ping":
                    # an explicit ping on an unbound connection is the first handshake too
                    result = self._send(client, command, args) if self._handshaken else self._handshake_ping(client)
                    ping, self._handshaken = result, True
                else:
                    result = self._send(client, command, args)
                return {"result": result, "session": self._session(client, ping, result)}
            finally:
                self._after_call()

    def write(self, command: str, args: dict | None = None) -> dict:
        """Send ONE write command exactly once; return ``{"result", "session"}`` or raise BridgeError.

        Only ``WRITE_COMMANDS`` are accepted and a ``ping`` (``read("ping")``) must have bound the bridge
        identity on this connection first, so the write carries ``target_session``. There is no retry and
        no second route: any failure is classified by ``_classify_write_error`` (refused or unknown) and
        unbinds the identity, so the next write needs a fresh ping. Guards, latch and receipts belong to
        ``fl_studio.write.GuardedWriter``; nothing here decides whether a write is wise.
        """
        if command not in WRITE_COMMANDS:
            raise BridgeError("COMMAND_NOT_ALLOWED", f"{command!r} is not a write command", REFUSED,
                              {"proof": "command is not in WRITE_COMMANDS; nothing was sent"})
        args = dict(args or {})
        with self._lock:
            self._before_call()
            try:
                if self._client is None or not self._handshaken:
                    raise BridgeError("NOT_HANDSHAKEN", "a ping must bind the bridge session before a write", REFUSED,
                                      {"proof": "no ping on this connection; nothing was sent"})
                client = self._client
                guarded = args.get("session_fingerprint")
                expected = guarded if isinstance(guarded, str) else None
                try:
                    # the one and only send; it waits only while another process owns the port and nothing was sent
                    result = self._call_waiting(client, command, args)
                except Exception as exc:  # noqa: BLE001
                    self._handshaken = False
                    raise self._note_wait(_classify_write_error(client, exc, command, expected), exc) from exc
                return {"result": result, "session": self._session(client, None, result)}
            finally:
                self._after_call()

    @staticmethod
    def _session(client: Any, ping: Any, result: Any) -> dict:
        """Identity fields: the client's bound peer identity when it has one, else ping/result."""
        peer = getattr(client, "_peer_identity", None)  # (session, source sha256) after a v1 ping
        bound = isinstance(peer, tuple) and len(peer) == 2
        sources = [part for part in (ping, result) if isinstance(part, dict)]

        def pick(key: str) -> Any:
            return next((part[key] for part in sources if part.get(key) is not None), None)

        transport = getattr(client, "transport", None)
        return {"session_fingerprint": peer[0] if bound else pick("session_fingerprint"),
                "bridge_source_sha256": peer[1] if bound else pick("bridge_source_sha256"),
                "fl_version": pick("fl_version"), "bridge_protocol": pick("protocol"),
                "transport": transport if isinstance(transport, str) else None}

    def close(self) -> None:
        """Drop the transport (releases the MIDI port) and forget the connection."""
        with self._lock:
            self._before_call()
            self._close_locked()
