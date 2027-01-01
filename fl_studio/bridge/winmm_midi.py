"""Pure-stdlib ctypes backend for Windows Multimedia MIDI (``winmm.dll``).

Provides a drop-in fallback matching the subset of ``python-rtmidi`` used by
``fl_studio.bridge.client._MidiTransport`` when ``python-rtmidi`` wheels are
unavailable or ``FL_BRIDGE_MIDI_BACKEND=winmm`` is set on Windows.

Safety note on Windows WinMM callbacks:
Calling ``midiInAddBuffer`` or ``midiInClose`` directly inside a WinMM
``MIM_LONGDATA`` callback can deadlock Windows' multimedia driver stack.
Therefore the callback ONLY copies received SysEx bytes into a bounded deque
and pushes the buffer index onto a ``SimpleQueue``; a background recycler thread
re-arms buffers outside the callback.

The ``winmm`` DLL handle is injectable so unit tests run deterministically
without touching real hardware.
"""
from __future__ import annotations

import collections
import ctypes
import ctypes.wintypes as wintypes
import queue
import sys
import threading
import time
from collections.abc import Sequence
from typing import Any

MMSYSERR_NOERROR = 0
CALLBACK_FUNCTION = 0x00030000
MIM_DATA = 0x3C3
MIM_LONGDATA = 0x3C4
MHDR_DONE = 0x0001
SYSEX_BUFFER_SIZE = 4096
SYSEX_BUFFER_COUNT = 16
DEFAULT_QUEUE_SIZE_LIMIT = 4096
MAX_PORT_NAME = 32
_STOP_SENTINEL = -1
MIDIERR_STILLPLAYING = 65
SEND_TIMEOUT_S = 5.0
_STUCK: list[Any] = []


class WinMMError(OSError):
    """Raised when a WinMM MIDI API call returns a non-zero MMRESULT."""

    def __init__(self, func_name: str, code: int):
        super().__init__(f"{func_name} failed with MMRESULT {code}")
        self.func_name = func_name
        self.code = code


class MIDIINCAPSW(ctypes.Structure):
    _fields_ = [
        ("wMid", wintypes.WORD),
        ("wPid", wintypes.WORD),
        ("vDriverVersion", wintypes.UINT),
        ("szPname", wintypes.WCHAR * MAX_PORT_NAME),
        ("dwSupport", wintypes.DWORD),
    ]


class MIDIOUTCAPSW(ctypes.Structure):
    _fields_ = [
        ("wMid", wintypes.WORD),
        ("wPid", wintypes.WORD),
        ("vDriverVersion", wintypes.UINT),
        ("szPname", wintypes.WCHAR * MAX_PORT_NAME),
        ("wTechnology", wintypes.WORD),
        ("wVoices", wintypes.WORD),
        ("wNotes", wintypes.WORD),
        ("wChannelMask", wintypes.WORD),
        ("dwSupport", wintypes.DWORD),
    ]


class MIDIHDR(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", wintypes.DWORD),
        ("dwBytesRecorded", wintypes.DWORD),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", wintypes.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
        ("dwOffset", wintypes.DWORD),
        ("dwReserved", ctypes.c_size_t * 4),
    ]


if sys.platform == "win32":
    _CALLBACK_TYPE = ctypes.WINFUNCTYPE(
        None,
        wintypes.HANDLE,
        wintypes.UINT,
        ctypes.c_size_t,
        ctypes.c_size_t,
        ctypes.c_size_t,
    )
else:
    _CALLBACK_TYPE = ctypes.CFUNCTYPE(
        None,
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_size_t,
        ctypes.c_size_t,
        ctypes.c_size_t,
    )


def _default_winmm() -> Any:
    if sys.platform != "win32":
        raise WinMMError("load", -1)
    dll = ctypes.WinDLL("winmm")
    return dll


def _check(func_name: str, code: int) -> None:
    if code != MMSYSERR_NOERROR:
        raise WinMMError(func_name, int(code))


def _decode_short_message(dw_param1: int) -> list[int]:
    status = dw_param1 & 0xFF
    b1 = (dw_param1 >> 8) & 0xFF
    b2 = (dw_param1 >> 16) & 0xFF
    if status >= 0xF8:
        return [status]
    if status in (0xF1, 0xF3):
        return [status, b1]
    if status == 0xF2:
        return [status, b1, b2]
    msg_type = status & 0xF0
    if msg_type in (0xC0, 0xD0):
        return [status, b1]
    if msg_type in (0x80, 0x90, 0xA0, 0xB0, 0xE0):
        return [status, b1, b2]
    return [status, b1, b2]


def _encode_short_message(message: Sequence[int]) -> int:
    value = 0
    for idx, byte in enumerate(message[:3]):
        value |= (int(byte) & 0xFF) << (8 * idx)
    return value


class MidiIn:
    """``python-rtmidi``-compatible MIDI input backed by ``winmm.dll``."""

    def __init__(self, queue_size_limit: int = DEFAULT_QUEUE_SIZE_LIMIT, *, winmm: Any = None):
        if isinstance(queue_size_limit, bool) or not isinstance(queue_size_limit, int) or queue_size_limit < 1:
            raise ValueError("queue_size_limit must be a positive integer")
        self._winmm = winmm if winmm is not None else _default_winmm()
        self._queue_limit = queue_size_limit
        self._messages: collections.deque[tuple[list[int], float]] = collections.deque(maxlen=queue_size_limit)
        self._lock = threading.Lock()
        self._recycle: queue.SimpleQueue[int] = queue.SimpleQueue()
        self._handle: Any = None
        self._callback_ref: Any = None
        self._buffers: list[ctypes.Array[ctypes.c_char]] = []
        self._headers: list[MIDIHDR] = []
        self._recycler: threading.Thread | None = None
        self._closing = False
        self._last_time = time.monotonic()
        self._ignore_sysex = True
        self._ignore_timing = True
        self._ignore_active_sense = True

    def get_ports(self) -> list[str]:
        count = int(self._winmm.midiInGetNumDevs())
        names: list[str] = []
        caps = MIDIINCAPSW()
        for idx in range(count):
            code = self._winmm.midiInGetDevCapsW(idx, ctypes.byref(caps), ctypes.sizeof(caps))
            _check("midiInGetDevCapsW", code)
            names.append(str(caps.szPname))
        return names

    def ignore_types(self, sysex: bool = True, timing: bool = True, active_sense: bool = True) -> None:
        self._ignore_sysex = bool(sysex)
        self._ignore_timing = bool(timing)
        self._ignore_active_sense = bool(active_sense)

    def _enqueue(self, data: list[int]) -> None:
        now = time.monotonic()
        with self._lock:
            delta = max(0.0, now - self._last_time)
            self._last_time = now
            self._messages.append((data, delta))

    def _handle_callback(self, _hmi: Any, msg: int, _instance: int, param1: int, _param2: int) -> None:
        if self._closing:
            return
        if msg == MIM_DATA:
            data = _decode_short_message(int(param1))
            if not data:
                return
            status = data[0]
            if self._ignore_timing and status == 0xF8:
                return
            if self._ignore_active_sense and status == 0xFE:
                return
            self._enqueue(data)
        elif msg == MIM_LONGDATA:
            if not param1:
                return
            hdr = MIDIHDR.from_address(int(param1))
            recorded = int(hdr.dwBytesRecorded)
            idx = int(hdr.dwUser)
            if not self._ignore_sysex and recorded > 0 and hdr.lpData:
                raw = ctypes.string_at(hdr.lpData, recorded)
                self._enqueue(list(raw))
            if not self._closing and 0 <= idx < len(self._headers):
                self._recycle.put(idx)

    def _recycle_loop(self) -> None:
        while not self._closing:
            try:
                idx = self._recycle.get(timeout=0.1)
            except queue.Empty:
                continue
            if idx == _STOP_SENTINEL or self._closing or self._handle is None:
                break
            hdr = self._headers[idx]
            hdr.dwBytesRecorded = 0
            hdr.dwFlags &= ~MHDR_DONE
            try:
                self._winmm.midiInAddBuffer(self._handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
            except OSError:
                break

    def open_port(self, port_index: int) -> None:
        if self._handle is not None:
            self.close_port()
        ports = self.get_ports()
        if isinstance(port_index, bool) or not isinstance(port_index, int) or not (0 <= port_index < len(ports)):
            raise ValueError(f"MIDI input port index out of range: {port_index}")
        self._closing = False
        self._last_time = time.monotonic()
        handle = wintypes.HANDLE()
        self._callback_ref = _CALLBACK_TYPE(self._handle_callback)
        code = self._winmm.midiInOpen(
            ctypes.byref(handle),
            port_index,
            self._callback_ref,
            0,
            CALLBACK_FUNCTION,
        )
        _check("midiInOpen", code)
        self._handle = handle
        self._buffers = []
        self._headers = []
        try:
            for idx in range(SYSEX_BUFFER_COUNT):
                buf = ctypes.create_string_buffer(SYSEX_BUFFER_SIZE)
                hdr = MIDIHDR()
                hdr.lpData = ctypes.addressof(buf)
                hdr.dwBufferLength = SYSEX_BUFFER_SIZE
                hdr.dwBytesRecorded = 0
                hdr.dwUser = idx
                _check("midiInPrepareHeader", self._winmm.midiInPrepareHeader(self._handle, ctypes.byref(hdr), ctypes.sizeof(hdr)))
                _check("midiInAddBuffer", self._winmm.midiInAddBuffer(self._handle, ctypes.byref(hdr), ctypes.sizeof(hdr)))
                self._buffers.append(buf)
                self._headers.append(hdr)
            _check("midiInStart", self._winmm.midiInStart(self._handle))
        except Exception:
            self.close_port()
            raise
        self._recycler = threading.Thread(target=self._recycle_loop, name="winmm-sysex-recycler", daemon=True)
        self._recycler.start()

    def get_message(self) -> tuple[list[int], float] | None:
        with self._lock:
            if not self._messages:
                return None
            return self._messages.popleft()

    def close_port(self) -> None:
        handle = self._handle
        self._closing = True
        self._recycle.put(_STOP_SENTINEL)
        if handle is not None:
            try:
                self._winmm.midiInStop(handle)
            except Exception:
                pass
            try:
                self._winmm.midiInReset(handle)
            except Exception:
                pass
        recycler, self._recycler = self._recycler, None
        if recycler is not None and recycler.is_alive():
            recycler.join(timeout=1.0)
        if handle is not None:
            for hdr in self._headers:
                try:
                    self._winmm.midiInUnprepareHeader(handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
                except Exception:
                    pass
            try:
                self._winmm.midiInClose(handle)
            except Exception:
                pass
        self._handle = None
        self._headers = []
        self._buffers = []
        self._callback_ref = None
        with self._lock:
            self._messages.clear()


class MidiOut:
    """``python-rtmidi``-compatible MIDI output backed by ``winmm.dll``."""

    def __init__(self, *, winmm: Any = None):
        self._winmm = winmm if winmm is not None else _default_winmm()
        self._handle: Any = None
        self._lock = threading.Lock()

    def get_ports(self) -> list[str]:
        count = int(self._winmm.midiOutGetNumDevs())
        names: list[str] = []
        caps = MIDIOUTCAPSW()
        for idx in range(count):
            code = self._winmm.midiOutGetDevCapsW(idx, ctypes.byref(caps), ctypes.sizeof(caps))
            _check("midiOutGetDevCapsW", code)
            names.append(str(caps.szPname))
        return names

    def open_port(self, port_index: int) -> None:
        if self._handle is not None:
            self.close_port()
        ports = self.get_ports()
        if isinstance(port_index, bool) or not isinstance(port_index, int) or not (0 <= port_index < len(ports)):
            raise ValueError(f"MIDI output port index out of range: {port_index}")
        handle = wintypes.HANDLE()
        code = self._winmm.midiOutOpen(ctypes.byref(handle), port_index, 0, 0, 0)
        _check("midiOutOpen", code)
        self._handle = handle

    def send_message(self, message: Sequence[int]) -> None:
        if self._handle is None:
            raise WinMMError("send_message", -1)
        data = [int(b) for b in message]
        if not data:
            return
        if any(b < 0 or b > 0xFF for b in data):
            raise ValueError("MIDI message bytes must be in 0..255")
        with self._lock:
            if data[0] == 0xF0:
                raw = bytes(data)
                buf = ctypes.create_string_buffer(raw, len(raw))
                hdr = MIDIHDR()
                hdr.lpData = ctypes.addressof(buf)
                hdr.dwBufferLength = len(raw)
                hdr.dwBytesRecorded = len(raw)
                _check("midiOutPrepareHeader", self._winmm.midiOutPrepareHeader(self._handle, ctypes.byref(hdr), ctypes.sizeof(hdr)))
                try:
                    _check("midiOutLongMsg", self._winmm.midiOutLongMsg(self._handle, ctypes.byref(hdr), ctypes.sizeof(hdr)))
                finally:
                    # the driver may still read the buffer: it is free only when unprepare no longer says "still playing"
                    end = time.monotonic() + SEND_TIMEOUT_S
                    while self._winmm.midiOutUnprepareHeader(self._handle, ctypes.byref(hdr), ctypes.sizeof(hdr)) == MIDIERR_STILLPLAYING:
                        if time.monotonic() > end:
                            self._winmm.midiOutReset(self._handle)
                            _STUCK.append((buf, hdr))       # never freed: the driver may still hold it
                            raise WinMMError("midiOutLongMsg (still playing)", MIDIERR_STILLPLAYING)
                        time.sleep(0.001)
            else:
                if len(data) > 3:
                    raise ValueError("short MIDI message must be 1..3 bytes")
                _check("midiOutShortMsg", self._winmm.midiOutShortMsg(self._handle, _encode_short_message(data)))

    def close_port(self) -> None:
        handle, self._handle = self._handle, None
        if handle is not None:
            try:
                self._winmm.midiOutReset(handle)
            except Exception:
                pass
            try:
                self._winmm.midiOutClose(handle)
            except Exception:
                pass
