"""Why there is no contact with FL Studio, and what to do about it. Reads only: no MIDI port is opened, nothing is
sent to FL and no file is written. Answers carry no user paths."""
from __future__ import annotations

import re
import os
from typing import Callable, Mapping

from . import redact
from .bridge import host_config, install, stamp
from .providers import midi


def _list_ports() -> tuple[list[str], list[str]]:
    """(input names, output names) of the MIDI endpoints; listing does not open any of them."""
    import rtmidi

    reader, writer = rtmidi.MidiIn(), rtmidi.MidiOut()
    try:
        return list(reader.get_ports()), list(writer.get_ports())
    finally:
        reader.delete()
        writer.delete()


def _script_state() -> str:
    """"missing", "current" or "different": the installed bridge script against the one in this package."""
    target = install.target_path()
    if not target.is_file():
        return "missing"
    expected, _digest = stamp.stamp_bridge_source(install.bridge_source_path().read_bytes())
    installed = target.read_bytes()
    return "current" if installed.replace(b"\r\n", b"\n") == expected.replace(b"\r\n", b"\n") else "different"


def _fl_ports() -> list[tuple[str, int]]:
    """(name, number) of the MIDI inputs switched on in FL's settings with our script; from the newest FL in which the script was chosen."""
    import winreg
    base, rows = r"Software\Image-Line", []
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base) as root:
        versions = [winreg.EnumKey(root, i) for i in range(winreg.QueryInfoKey(root)[0])]
    for version in sorted((v for v in versions if v.startswith("FL Studio ")), key=lambda v: (len(v), v), reverse=True):
        chosen = False
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, rf"{base}\{version}\Devices\MIDI input") as devices:
                for i in range(winreg.QueryInfoKey(devices)[0]):
                    name = winreg.EnumKey(devices, i)
                    with winreg.OpenKey(devices, name) as device:
                        value = lambda field: winreg.QueryValueEx(device, field)[0]
                        try:
                            if value("ScriptFolder") == "Universal Bridge":
                                chosen = True
                                if int(value("Enabled")) == 1 and int(value("Port")) >= 0:
                                    rows.append((name, int(value("Port"))))
                        except (OSError, TypeError, ValueError):
                            continue
        except OSError:
            continue
        if chosen:
            break
    return rows


def _fl_running() -> bool:
    from .providers.render import fl_is_running
    return fl_is_running()


# Advice when every check passed and the call still failed, by error code
_BY_CODE = {
    "PORT_OWNED": ("another process holds the MIDI port",
                   "close the other MCP client or wait until it releases the port (about 15 s idle), then retry"),
    "PROTOCOL_MISMATCH": ("the script running in FL speaks another protocol version",
                          "press Reload script in View > Script output, or restart FL"),
    "IDENTITY_MISMATCH": ("a reply could not be attributed to this request",
                          "make sure only one fl-studio server and one FL Studio instance are running"),
}
_NO_ANSWER = ("FL does not answer on the configured port",
              "in FL: Options > MIDI settings, enable the port under Input with controller type 'Universal Bridge' and "
              "under Output with the same port number; then View > Script output must show "
              "'[UniversalBridge] ready' (press Reload script if not)")


def diagnose(code: str | None = None, *, environ: Mapping[str, str] | None = None,
             list_ports: Callable[[], tuple[list[str], list[str]]] | None = None,
             fl_running: Callable[[], bool] | None = None, script_state: Callable[[], str] | None = None,
             importable: Callable[[], bool] | None = None, fl_ports: Callable[[], list[tuple[str, int]]] | None = None) -> dict:
    """``{"checks": [{"check", "ok", "detail"}], "cause", "next_step"}``; ``ok`` is None when a check could not run.
    ``code`` is the error code of the failed call. The first failed check names the cause."""
    env = os.environ if environ is None else environ
    checks: list[dict] = []
    advice: list[tuple[str, str]] = []
    fixes: dict[str, str] = {}

    def check(name: str, probe: Callable[[], tuple[bool, str, str, str]]) -> None:
        try:
            ok, detail, cause, step = probe()
        except Exception as exc:  # noqa: BLE001 - a diagnosis must not fail
            checks.append({"check": name, "ok": None, "detail": f"could not check ({type(exc).__name__})"})
            return
        checks.append({"check": name, "ok": ok, "detail": redact.paths(detail)})
        if not ok:
            advice.append((cause, step))
            fixes[name] = step

    query = host_config.midi_port_query(environ=env)
    enabled = env.get("FL_BRIDGE_ENABLE_MIDI", "").strip() == "1"

    check("midi_enabled", lambda: (
        enabled, f"FL_BRIDGE_ENABLE_MIDI is {'1' if enabled else 'not set to 1'}",
        "the server was started without the MIDI transport",
        "set FL_BRIDGE_ENABLE_MIDI=1 in the server's env in the client configuration and restart the client"))
    check("port_configured", lambda: (
        query is not None, f"FL_BRIDGE_MIDI_PORT is {query!r}" if query else "FL_BRIDGE_MIDI_PORT is not set",
        "no MIDI port is configured for the server",
        "set FL_BRIDGE_MIDI_PORT to the virtual MIDI port name (for a new installation: Selekta MCP Studio FL Community, made in loopMIDI) and restart"))

    def backend():
        ok = (importable or midi.bridge_importable)()
        if ok and list_ports is None:
            try:
                import rtmidi  # noqa: F401
            except ImportError:
                ok = False
        return ok, "python-rtmidi and the bridge client load" if ok else "the bridge client cannot be loaded", \
            "the Python environment is incomplete", "install the requirements: pip install -r requirements.txt"

    check("backend", backend)

    def port_visible():
        inputs, outputs = (list_ports or _list_ports)()
        problems = []
        for direction, names in (("input", inputs), ("output", outputs)):
            try:
                host_config.match_midi_port(query, names, direction=direction)
            except host_config.MidiPortMatchError as exc:
                problems.append(f"{direction}: {exc.reason}; available: {names[:8]}")
        return (not problems, "; ".join(problems) or "the configured port exists as input and output",
                "the configured MIDI port is not available on this computer",
                "start loopMIDI (or create the port) and check the name in FL_BRIDGE_MIDI_PORT")

    if query is not None:
        check("port_visible", port_visible)

    def running():
        ok = (fl_running or _fl_running)()
        return ok, "FL Studio is running" if ok else "no FL Studio process", "FL Studio is not running", \
            "start FL Studio and wait until the project is loaded"

    check("fl_running", running)

    def script():
        state = (script_state or _script_state)()
        detail = {"current": "the installed bridge script matches this package",
                  "missing": "the bridge script is not installed in FL's Settings/Hardware/Universal Bridge",
                  "different": "the installed bridge script differs from the one in this package"}[state]
        return state == "current", detail, detail, \
            "install it (docs/BRIDGE-INSTALL.md), then restart FL or press Reload script"

    check("script_installed", script)

    def port_number():
        plain = lambda name: re.sub(r" \d+$", "", name).casefold()        # rtmidi adds the position of the port
        here = {plain(name) for name in (list_ports or _list_ports)()[0]}
        same: dict[int, list[str]] = {}
        for name, number in (fl_ports or _fl_ports)():
            if plain(name) in here:
                same.setdefault(number, []).append(name)
        shared = [f"{' and '.join(names)} have number {number} in the settings this program sees" for number, names in same.items()
                  if len(names) > 1 and (query is None or plain(query) in map(plain, names))]
        return not shared, "; ".join(shared) or "no two ports with the bridge script share a number in FL", \
            "two MIDI ports with the bridge script have the same port number in FL, so its answers go to the wrong one", \
            "look at Options > MIDI settings in FL. Same number there: give the old port another one (Input and Output) or switch it off, then restart FL. Different numbers there: " \
            "the desktop app of the assistant keeps an old copy of FL's settings and hands it to an FL started from here; the user starts FL from the Start menu"

    check("port_number", port_number)

    if advice:
        cause, step = advice[0]
    else:
        cause, step = _BY_CODE.get(code or "", _NO_ANSWER)
    return {"checks": checks, "cause": cause, "next_step": step, "advice": fixes}
