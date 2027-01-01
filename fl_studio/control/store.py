"""Everything the settings window reads and changes, without any window. State is ``root/state``, knowledge ``root/knowledge``.

The server imports ``disabled_operations``, ``PolicyUnreadable`` and ``apply_to`` from here, so this module never imports tkinter and
loads the other modules of the package only inside the functions that need them.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Iterator, MutableMapping

SWITCHES = ("piano_roll", "fl_front", "gopher")
PATH_SETTINGS = ("FL_STUDIO_PATH", "FL_STUDIO_USER_DATA_DIR", "FL_FACTORY_DATA_ROOT", "FL_EXTRA_PRESET_ROOTS", "FL_LOOPCLOUD_HOME",
                 "FL_SEPARATOR_PYTHON", "FL_SEPARATOR_MODELS")
FILE_SETTINGS = ("FL_STUDIO_PATH", "FL_SEPARATOR_PYTHON")          # the rest are folders
LIST_SETTING, BACKEND_SETTING = "FL_EXTRA_PRESET_ROOTS", "FL_BRIDGE_MIDI_BACKEND"
BACKENDS = ("auto", "rtmidi", "winmm")
SETTING_NAMES = PATH_SETTINGS + (BACKEND_SETTING,)                 # FL_BRIDGE_ALLOW_DESKTOP_INPUT is a safety setting: never here
MAX_NOTE = 60000
NOTES_FOLDER = "my-notes"
_NOTE_NAME = re.compile(r"[\w \-]{1,60}")
_RESERVED = {"con", "prn", "aux", "nul"} | {f"{port}{n}" for port in ("com", "lpt") for n in "0123456789¹²³"}
# Operations that change nothing. Any other one, also a new one, can be turned off.
_READS = frozenset(
    [f"samples.{name}" for name in ("find", "similar", "details", "packs", "tags", "stats")]
    + [f"audio.{name}" for name in ("bars", "loudness", "compare", "masking", "tempo_key", "beat_grid", "transcribe_mono",
                                    "transcribe_drums", "transcribe_chords", "stem_plan", "separate_status")]
    + [f"flp.{name}" for name in ("inspect", "notes", "verify", "scan_template", "list_donor_channels")]
    + [f"midi.{name}" for name in ("inspect", "read", "scores", "read_score")]
    + [f"presets.{name}" for name in ("list", "inspect", "similar")]
    + ["plan.preflight", "plan.harmony", "plan.chords", "plan.structure", "bank.list", "bank.get", "bank.pick", "music.validate",
       "music.measure", "kb.search", "kb.read", "kb.bases", "kb.open", "gopher.status", "gopher.reply"])


class StoreError(Exception):
    """A refused request: ``code`` picks the sentence the window shows, ``detail`` is safe to show next to it."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code, self.detail = code, detail


class PolicyUnreadable(StoreError):
    """The file of turned-off operations exists but cannot be trusted; the server must then refuse writes."""

    def __init__(self, detail: str = ""):
        super().__init__("policy_unreadable", detail)


def hide_home(text: object) -> str:
    """The home folder as ``~`` and nothing else changed, so that a shown path can be saved again."""
    parts = Path.home().parts
    if len(parts) < 2:
        return str(text)
    pattern = r"[\\/]+".join(re.escape(part.rstrip("\\/")) for part in parts)
    return re.sub(pattern + r"""(?=$|[\\/;'"\n])""", "~", str(text), flags=re.IGNORECASE)


def tidy(text: object) -> str:
    """For messages and logs: no home folder in any spelling."""
    from .. import redact
    return redact.paths(hide_home(text))


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _write(path: Path, text: str) -> None:
    """Atomic, UTF-8 without BOM."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(text.encode("utf-8"))
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def _read_dict(path: Path) -> dict:
    """``{}`` when missing, unreadable or not an object."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


@contextlib.contextmanager
def _locked(state_dir: Path, wait_s: float) -> Iterator[None]:
    from .. import write
    Path(state_dir).mkdir(parents=True, exist_ok=True)
    try:
        with write.mutation_lock(state_dir, wait_s):
            yield
    except write.MutationBusy:
        raise StoreError("busy") from None


# ------------------------------------------------------------------ operations the owner turned off

def operations_path(state_dir: Path) -> Path:
    return Path(state_dir) / "operations" / "policy.json"


@contextlib.contextmanager
def _policy_lock(state_dir: Path, wait_s: float) -> Iterator[None]:
    """Its own lock: a pause must be possible while the assistant is in the middle of a long mutation."""
    from .. import write
    try:
        handle = write._open_and_lock(Path(state_dir) / "operations" / "policy.lock", time.monotonic() + wait_s)
    except write.MutationBusy:
        raise StoreError("busy") from None
    try:
        yield
    finally:
        write._release_fd(handle)


def _policy(state_dir: Path) -> tuple[frozenset[str], bool]:
    """(turned-off operations, paused); a missing file means none and not paused."""
    try:
        data = json.loads(operations_path(state_dir).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return frozenset(), False
    except (OSError, ValueError, RecursionError) as exc:
        raise PolicyUnreadable(type(exc).__name__) from None
    names = data.get("disabled") if isinstance(data, dict) else None
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise PolicyUnreadable("wrong shape")
    pause = data.get("paused", False)
    if not isinstance(pause, bool):
        raise PolicyUnreadable("wrong shape")
    return frozenset(names), pause


def disabled_operations(state_dir: Path) -> frozenset[str]:
    """Short names of the turned-off operations; a missing file means none."""
    return _policy(state_dir)[0]


def paused(state_dir: Path) -> bool:
    """The owner's pause: the assistant may only read."""
    return _policy(state_dir)[1]


def _save_policy(state_dir: Path, names: frozenset[str] | set[str], pause: bool) -> None:
    data = {"disabled": sorted(names), "changed": _now(), **({"paused": True} if pause else {})}
    _write(operations_path(state_dir), json.dumps(data, indent=1))


def known_operations() -> list[dict]:
    """``{"name", "tool", "summary", "changes"}`` of every operation in the registry, by its short name."""
    from .. import registry
    return [{"name": registry.short_name(op.name), "tool": op.tool, "summary": op.summary, "changes": op.name not in _READS
             and not op.name.startswith("fl.state.")} for op in registry.operations()]


def blocker(state_dir: Path) -> Callable[[str], bool]:
    """For ``registry.OWNER_OFF``: may this operation (registry name) not run? A damaged file blocks everything that changes something."""
    from .. import registry

    def now() -> Callable[[str], bool]:
        try:
            names, pause = _policy(state_dir)
        except PolicyUnreadable:
            names, pause = frozenset(), True

        def decided(name: str) -> bool:
            changes = name not in _READS and not name.startswith("fl.state.")
            return (pause and changes) or registry.short_name(name) in names
        return decided

    def off(name: str) -> bool:
        return now()(name)

    off.now = now              # for registry.owner_decision: one reading for a whole mutation
    return off


def set_operation(state_dir: Path, name: str, enabled: bool, wait_s: float = 2.0) -> None:
    if name not in {row["name"] for row in known_operations() if row["changes"]}:
        raise StoreError("unknown_operation", str(name)[:80])
    with _policy_lock(state_dir, wait_s):
        found, pause = _policy(state_dir)
        names = set(found)
        names.discard(name) if enabled else names.add(name)
        _save_policy(state_dir, names, pause)


def set_pause(state_dir: Path, pause: bool, wait_s: float = 2.0) -> None:
    with _policy_lock(state_dir, wait_s):
        _save_policy(state_dir, disabled_operations(state_dir), bool(pause))


# ------------------------------------------------------------------ settings read when the server starts

def settings_path(state_dir: Path) -> Path:
    return Path(state_dir) / "settings.json"


def _checked(name: str, value: str, must_exist: bool) -> str:
    if any(mark in value for mark in "\0\r\n"):
        raise StoreError("bad_value", name)
    if name == BACKEND_SETTING:
        if value not in BACKENDS:
            raise StoreError("bad_backend", name)
        return value
    parts = [part.strip() for part in (value.split(";") if name == LIST_SETTING else [value])]
    parts = [os.path.expanduser(part) for part in parts if part]
    if not parts:
        raise StoreError("bad_value", name)
    for part in parts:
        if not os.path.isabs(part):
            raise StoreError("not_absolute", name)
        if must_exist and not (os.path.isfile(part) if name in FILE_SETTINGS else os.path.isdir(part)):
            raise StoreError("not_found", name)
    return ";".join(parts)


def load_settings(state_dir: Path) -> dict[str, str]:
    """Only allowed names with a well-formed value; a path that has gone since it was saved is kept."""
    env = _read_dict(settings_path(state_dir)).get("env")
    found: dict[str, str] = {}
    for name in SETTING_NAMES:
        value = env.get(name) if isinstance(env, dict) else None
        if isinstance(value, str):
            with contextlib.suppress(StoreError):
                found[name] = _checked(name, value, False)
    return found


def save_setting(state_dir: Path, name: str, value: str | None, wait_s: float = 2.0) -> None:
    """None or an empty value removes the setting."""
    if name not in SETTING_NAMES:
        raise StoreError("unknown_setting", str(name)[:80])
    value = _checked(name, value, True) if value else None
    with _locked(state_dir, wait_s):
        data = {}
        if settings_path(state_dir).exists():
            data = _read_dict(settings_path(state_dir))
            if not isinstance(data.get("env"), dict):      # damaged or locked: writing now would lose the other settings
                raise StoreError("settings_unreadable")
        env = data.get("env", {})
        env.pop(name, None) if value is None else env.update({name: value})
        _write(settings_path(state_dir), json.dumps({**data, "env": env}, ensure_ascii=False, indent=1))


def apply_to(environ: MutableMapping[str, str], state_dir: Path) -> None:
    """What the client's configuration already set wins."""
    for name, value in load_settings(state_dir).items():
        if name not in environ:
            environ[name] = value


# ------------------------------------------------------------------ the window's store

class Store:
    def __init__(self, root: Path, lock_wait_s: float = 2.0):
        self.root, self.wait = Path(root), lock_wait_s
        self.state, self.knowledge = self.root / "state", self.root / "knowledge"
        self.control = self.state / "control"
        self.notes = self.knowledge / NOTES_FOLDER

    # -------- switches

    def switch_on(self, name: str) -> bool:
        from .. import piano_roll
        from ..providers import fl_front, gopher
        if name == "piano_roll":
            return piano_roll.switched_on(self.state)
        if name == "fl_front":
            return fl_front.switched_on(self.state)
        if name == "gopher":
            return gopher.approval_policy(gopher.Paths.default(self.root))["auto_approve"] is True
        raise StoreError("unknown_switch", str(name)[:80])

    def set_switch(self, name: str, enabled: bool) -> None:
        from .. import piano_roll
        from ..providers import fl_front, gopher
        before = self.switch_on(name)
        try:
            with _locked(self.state, self.wait):
                if name == "piano_roll":
                    piano_roll.set_switch(self.state, enabled)
                elif name == "fl_front":
                    fl_front.set_switch(self.state, enabled)
                else:
                    gopher.set_approval_policy(enabled, "settings window", gopher.Paths.default(self.root))
        except OSError as exc:
            raise StoreError("write_failed", type(exc).__name__) from None
        self._log(f"switch:{name}", before, bool(enabled))
        seen = self._seen()
        if seen:
            seen["switches"][name] = bool(enabled)
            self._save_seen(seen)

    # -------- operations and settings

    def set_operation(self, name: str, enabled: bool) -> None:
        before = name not in disabled_operations(self.state)
        try:
            set_operation(self.state, name, enabled, self.wait)
        except OSError as exc:
            raise StoreError("write_failed", type(exc).__name__) from None
        self._log(f"operation:{name}", before, bool(enabled))
        seen = self._seen()
        if seen:
            names = set(seen["disabled"])
            names.discard(name) if enabled else names.add(name)
            self._save_seen({**seen, "disabled": sorted(names)})

    def save_setting(self, name: str, value: str | None, by: str = "window") -> None:
        before = load_settings(self.state).get(name)
        try:
            save_setting(self.state, name, value, self.wait)
        except OSError as exc:
            raise StoreError("write_failed", type(exc).__name__) from None
        self._log(f"setting:{name}", before, load_settings(self.state).get(name), by)

    # -------- pause, lamps, history and the report

    def paused(self) -> bool | None:
        """None when the policy file is damaged."""
        try:
            return paused(self.state)
        except PolicyUnreadable:
            return None

    def set_pause(self, pause: bool) -> None:
        before = self.paused()
        try:
            set_pause(self.state, pause, self.wait)
        except OSError as exc:
            raise StoreError("write_failed", type(exc).__name__) from None
        self._log("pause", before, bool(pause))
        seen = self._seen()
        if seen:
            self._save_seen({**seen, "paused": bool(pause)})

    def latched(self) -> bool:
        return (self.state / "write-latch.json").exists()

    def fl_open(self) -> bool | None:
        """What this computer's list of processes says; FL is not contacted."""
        try:
            from ..providers.render import fl_is_running
            return fl_is_running()
        except Exception:  # noqa: BLE001 - the lamp then says unknown
            return None

    def history(self) -> list[dict]:
        from . import history
        return history.read(self.state)

    def report(self, language: str, status: dict | None) -> str:
        import platform

        from .. import __version__
        from . import history
        return history.report(language, __version__, platform.platform(), self.first_steps()["steps"], self.clients(),
                              status, self.history())

    # -------- first steps

    def first_steps(self) -> dict:
        from .. import setup_steps
        return {"steps": setup_steps.state(self.root), "ffmpeg": shutil.which("ffmpeg") is not None}

    def install_bridge(self) -> bool:
        """True when the script was written, False when it was already current."""
        from .. import setup_steps
        try:
            outcome = setup_steps.install_bridge(self.root)
        except setup_steps.StepError as exc:
            raise StoreError(exc.code, tidy(exc.detail)) from None
        if outcome["changed"]:
            self._log("bridge", None, {"installed": True, "backup": outcome["backup"] is not None})
        return outcome["changed"]

    # -------- MCP clients, only through client_setup

    def client_state(self, client: str) -> dict:
        """``registered`` is None when the configuration cannot be judged; nothing of the file itself is returned."""
        from .. import client_setup
        row = {"client": client, "installed": False, "registered": None, "port": None, "problem": ""}
        try:
            row["installed"] = client_setup.is_installed(client)
            row["port"] = client_setup.configured_port(client)
            try:
                action = client_setup.preview_client(client, entry=client_setup.build_entry(self.root))["action"]
                row["registered"] = action in ("unchanged", "replace")
            except client_setup.SetupError as exc:
                if exc.code != "ENTRY_EXISTS":
                    raise
                row["registered"] = True
        except (client_setup.SetupError, OSError) as exc:
            row["problem"] = tidy(getattr(exc, "message", type(exc).__name__))
        return row

    def clients(self) -> list[dict]:
        from .. import client_setup
        return [self.client_state(client) for client in client_setup.CLIENTS]

    @contextlib.contextmanager
    def _client_errors(self) -> Iterator[None]:
        from .. import client_setup
        try:
            yield
        except client_setup.SetupError as exc:
            raise StoreError("client", tidy(exc.message)) from None
        except OSError as exc:
            raise StoreError("client", type(exc).__name__) from None

    def preview(self, client: str, port: str) -> dict:
        """The answer of ``preview_client``; give it to ``apply`` so that exactly what was shown is written."""
        from .. import client_setup
        with self._client_errors():
            entry = client_setup.build_entry(self.root, midi_port=port)
            current = client_setup.configured_port(client)
            replace = current is not None and current != port
            try:
                answer = client_setup.preview_client(client, entry=entry, replace=replace)
            except client_setup.SetupError as exc:
                if exc.code != "ENTRY_EXISTS" or replace:
                    raise
                replace = True                   # same port, but for example the folder of an older installation
                answer = client_setup.preview_client(client, entry=entry, replace=True)
        return {**answer, "write": entry, "port": port, "old_port": current, "replace": replace}

    def apply(self, preview: dict) -> str:
        from .. import client_setup
        client, port = preview["client"], preview["port"]
        with self._client_errors():
            result = client_setup.apply_client(client, entry=preview["write"], replace=preview["replace"],
                                               expected_sha256=preview["before_sha256"], backup_dir=self.state / "client_setup")
        if result["action"] != "unchanged":
            self._log(f"client:{client}", {"port": preview["old_port"]}, {"port": port, "action": result["action"]})
        return result["action"]

    def undo(self, client: str) -> str:
        from .. import client_setup
        before = self.client_state(client)["port"]
        with self._client_errors():
            result = client_setup.undo_client(client, backup_dir=self.state / "client_setup")
        self._log(f"client:{client}", {"port": before}, {"port": self.client_state(client)["port"], "action": result["action"]})
        return result["action"]

    # -------- knowledge

    def chapters(self) -> list[str]:
        """Shipped chapters (read only), as paths below knowledge/."""
        root = self.knowledge.resolve()
        found = (p.relative_to(self.knowledge) for p in self.knowledge.rglob("*.md") if p.is_file() and p.resolve().is_relative_to(root))
        return sorted(p.as_posix() for p in found if p.parts[0].lower() != NOTES_FOLDER)

    def read_chapter(self, chapter: str) -> str:
        if chapter not in self.chapters():
            raise StoreError("note_missing")
        try:
            return (self.knowledge / chapter).read_text(encoding="utf-8-sig", errors="replace")
        except OSError as exc:
            raise StoreError("read_failed", type(exc).__name__) from None

    def knowledge_index(self, chapters: list[str], notes: list[str]) -> list[dict]:
        """``{"kind", "name", "title", "text"}`` of the named files, notes first; an unreadable one keeps its name."""
        from . import reader
        rows = []
        for kind, name in [("n", note) for note in notes] + [("c", chapter) for chapter in chapters]:
            try:
                path = self.note_path(name) if kind == "n" else self.knowledge / name
                text = path.read_text(encoding="utf-8-sig", errors="replace")
            except (OSError, StoreError):
                text = ""
            rows.append({"kind": kind, "name": name, "title": reader.title_of(text, name), "text": text})
        return rows

    def note_names(self) -> list[str]:
        names = []
        for path in [*self.notes.glob("*.md"), *self.notes.glob("*/*.md")]:           # a folder is a base of a style (fl_studio/bases.py)
            name = path.relative_to(self.notes).with_suffix("").as_posix()
            with contextlib.suppress(StoreError):
                if self.note_path(name).is_file():
                    names.append(name)
        return sorted(names, key=str.lower)

    def note_path(self, name: str) -> Path:
        """``name`` without ``.md``; anything that is not a plain file name in my-notes, or in one folder in it, is refused."""
        parts = name.split("/")
        if len(parts) > 2 or any(not _NOTE_NAME.fullmatch(part) or part != part.strip() or part.lower() in _RESERVED for part in parts):
            raise StoreError("bad_name")
        path = self.notes.resolve().joinpath(*parts[:-1], f"{parts[-1]}.md")
        if path.is_symlink() or path.resolve().parent != path.parent:     # a link would change or delete another file
            raise StoreError("bad_name")
        return path

    def read_note(self, name: str) -> str:
        try:
            return self.note_path(name).read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            raise StoreError("note_missing") from None
        except (OSError, UnicodeDecodeError) as exc:
            raise StoreError("read_failed", type(exc).__name__) from None

    def save_note(self, name: str, text: str, loaded: str | None) -> str:
        """``loaded`` is what was read before editing, None for a new note. Returns the saved text."""
        text = text.replace("\r\n", "\n")
        if len(text) > MAX_NOTE:
            raise StoreError("too_long")
        with self._beside_the_model(name):
            return self._save_note(name, text, loaded)

    @contextlib.contextmanager
    def _beside_the_model(self, name: str) -> Iterator[None]:
        """A file of a base is also written by assistants: one at a time. A plain note belongs to the window alone."""
        if "/" not in name:
            yield
            return
        from .. import write
        self.note_path(name)
        try:
            fd = write._open_and_lock(self.notes / ".bases.lock", time.monotonic() + 5)
        except write.MutationBusy:
            raise StoreError("write_failed", "busy") from None
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                write._unlock(fd)
            os.close(fd)

    def _save_note(self, name: str, text: str, loaded: str | None) -> str:
        path = self.note_path(name)
        current = self.read_note(name) if path.exists() else None
        if loaded is None and current is not None:
            raise StoreError("note_exists")
        if loaded is not None and current != loaded:
            raise StoreError("note_changed")
        try:
            _write(path, text)
        except OSError as exc:
            raise StoreError("write_failed", type(exc).__name__) from None
        self._log(f"note:{name}.md", None if current is None else {"chars": len(current)}, {"chars": len(text)})
        return text

    def delete_note(self, name: str, loaded: str) -> None:
        with self._beside_the_model(name):
            self._delete_note(name, loaded)

    def _delete_note(self, name: str, loaded: str) -> None:
        if self.read_note(name) != loaded:
            raise StoreError("note_changed")
        try:
            self.note_path(name).unlink()
        except OSError as exc:
            raise StoreError("write_failed", type(exc).__name__) from None
        self._log(f"note:{name}.md", {"chars": len(loaded)}, None)

    # -------- change log and changes made outside the window

    def _log(self, what: str, before: Any, after: Any, by: str = "window") -> None:
        def clean(value: Any) -> Any:
            if isinstance(value, dict):
                return {key: clean(item) for key, item in value.items()}
            return tidy(value) if isinstance(value, str) else value

        line = json.dumps({"time": _now(), "what": what, "before": clean(before), "after": clean(after), "by": by}, ensure_ascii=False)
        with contextlib.suppress(OSError):          # the change is made already; a full disk must not look like a refusal
            self.control.mkdir(parents=True, exist_ok=True)
            with open(self.control / "changes.jsonl", "a", encoding="utf-8", newline="\n") as handle:
                handle.write(line + "\n")

    def changes(self, limit: int = 200) -> list[dict]:
        try:
            lines = (self.control / "changes.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        rows = []
        for line in lines[-limit:]:
            with contextlib.suppress(ValueError):
                row = json.loads(line)
                if isinstance(row, dict):
                    rows.append(row)
        return rows

    def watched_files(self) -> list[Path]:
        from .. import piano_roll
        from ..providers import fl_front, gopher
        return [piano_roll.policy_path(self.state), fl_front.policy_path(self.state), gopher.Paths.default(self.root).policy,
                operations_path(self.state)]

    def stamps(self) -> tuple:
        """Cheap to compare: when it is equal, nothing has to be read."""
        def stamp(path: Path) -> tuple | None:
            try:
                info = path.stat()
            except OSError:
                return None
            return info.st_mtime_ns, info.st_size

        return tuple(stamp(path) for path in self.watched_files())

    def _seen(self) -> dict | None:
        data = _read_dict(self.control / "seen.json")
        return data if isinstance(data.get("switches"), dict) and isinstance(data.get("disabled"), list) else None

    def _save_seen(self, seen: dict) -> None:
        with contextlib.suppress(OSError):
            _write(self.control / "seen.json", json.dumps(seen, indent=1))

    def outside_changes(self) -> list[dict]:
        """``{"what", "before", "after"}`` of switches and operations changed by someone else since the last call."""
        seen = self._seen()
        now = {"switches": {name: self.switch_on(name) for name in SWITCHES}, "unreadable": False}
        try:
            names, now["paused"] = _policy(self.state)
            now["disabled"] = sorted(names)
        except PolicyUnreadable:
            now["disabled"], now["unreadable"] = (seen or {}).get("disabled", []), True
            now["paused"] = (seen or {}).get("paused", False)
        found: list[dict] = []
        if seen:
            if now["paused"] != seen.get("paused", False):
                found.append({"what": "pause", "before": not now["paused"], "after": now["paused"]})
            for name, value in now["switches"].items():
                if seen["switches"].get(name, value) != value:
                    found.append({"what": f"switch:{name}", "before": not value, "after": value})
            for name in sorted(set(seen["disabled"]) ^ set(now["disabled"])):
                enabled = name not in now["disabled"]
                found.append({"what": f"operation:{name}", "before": not enabled, "after": enabled})
            if now["unreadable"] != bool(seen.get("unreadable")):
                words = ("readable", "unreadable")
                found.append({"what": "operations", "before": words[not now["unreadable"]], "after": words[now["unreadable"]]})
        if now != seen:
            self._save_seen(now)
        for change in found:
            self._log(change["what"], change["before"], change["after"], "outside")
        return found

    # -------- readiness, language, errors

    def status(self) -> dict:
        """The doctor's answer for display; never raises. It opens no MIDI port and sends FL nothing."""
        try:
            from .. import diagnose, doctor

            def connection() -> dict:
                found = diagnose.diagnose()
                if "FL_BRIDGE_MIDI_PORT" not in os.environ:     # as in doctor.main: these live in the client's env
                    found["checks"] = [row for row in found["checks"] if row["check"] not in ("midi_enabled", "port_configured")]
                return found

            answer = doctor.examine(self.root, connection=connection)
            checks = [{"check": row["check"], "ok": row["ok"], "detail": tidy(row["detail"]), "fix": tidy(row.get("fix", ""))}
                      for row in answer["checks"]]
            return {"ok": True, "ready": answer["ready"], "next_step": tidy(answer["next_step"]), "checks": checks}
        except Exception as exc:  # noqa: BLE001 - the window shows what it can
            return {"ok": False, "ready": {}, "next_step": type(exc).__name__, "checks": []}

    def language(self) -> str | None:
        found = _read_dict(self.control / "window.json").get("language")
        return found if found in ("en", "pl") else None

    def set_language(self, language: str, by: str = "window") -> None:
        before = self.language()
        with contextlib.suppress(OSError):
            self._save_window(language=language)
            if by != "window":
                self._log("setting:language", before, language, by)

    def screen_on(self) -> bool:
        return _read_dict(self.control / "window.json").get("screen_on") is True

    def set_screen_on(self, on: bool) -> None:
        try:
            self._save_window(screen_on=bool(on))
        except OSError as exc:
            raise StoreError("write_failed", type(exc).__name__) from None

    def updates_on(self) -> bool:
        """Ask once a day whether a newer release exists; on until the user turns it off."""
        return _read_dict(self.control / "window.json").get("updates") is not False

    def set_updates_on(self, on: bool) -> None:
        try:
            self._save_window(updates=bool(on))
        except OSError as exc:
            raise StoreError("write_failed", type(exc).__name__) from None

    def after_changes(self) -> str:
        """How the open project is saved by itself after the assistant's changes (``keep_safe.WAYS``); off until the owner chooses."""
        from ..keep_safe import WAYS
        found = _read_dict(self.control / "window.json").get("after_changes")
        return found if found in WAYS else "off"

    def set_after_changes(self, way: str) -> None:
        from ..keep_safe import WAYS
        if way not in WAYS:
            raise StoreError("write_failed", str(way)[:40])
        before = self.after_changes()
        try:
            self._save_window(after_changes=way)
        except OSError as exc:
            raise StoreError("write_failed", type(exc).__name__) from None
        self._log("setting:after_changes", before, way)

    def last_save(self) -> dict:
        from .. import keep_safe
        return keep_safe.last(self.control / keep_safe.RECORD)

    def fl_copies(self) -> dict:
        from .. import fl_copies
        return fl_copies.read()

    def set_fl_copies(self, every: str) -> None:
        from .. import fl_copies
        before = fl_copies.read()["every"]
        try:
            fl_copies.change(every)
        except fl_copies.CopiesError as exc:
            raise StoreError(exc.code) from None
        self._log("setting:fl_copies", before, every)

    def update_seen(self) -> dict:
        return _read_dict(self.control / "update.json")

    def save_update_seen(self, seen: dict) -> None:
        with contextlib.suppress(OSError):
            _write(self.control / "update.json", json.dumps(seen))

    def _save_window(self, **values: Any) -> None:
        """``window.json``: what the window remembers about itself."""
        from .. import write
        self.control.mkdir(parents=True, exist_ok=True)
        try:
            handle = write._open_and_lock(self.control / "window.lock", time.monotonic() + 2)       # the server writes here too
        except write.MutationBusy:
            raise OSError("window.json is being written") from None
        try:
            _write(self.control / "window.json", json.dumps({**_read_dict(self.control / "window.json"), **values}))
        finally:
            write._release_fd(handle)

    def log_error(self, exc: BaseException) -> None:
        text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        with contextlib.suppress(OSError):
            self.control.mkdir(parents=True, exist_ok=True)
            with open(self.control / "error.log", "a", encoding="utf-8") as handle:
                handle.write(f"{_now()} {tidy(text)}\n")
