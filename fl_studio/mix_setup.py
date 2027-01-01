"""Ready-made mixer setups for ``fl_edit_project`` (field ``mix_setup``): buses, effect chains and effect sends.

Each entry is spelled out into the ordinary fields (``mixer_fx_chains``, ``mixer_sends``, ``mixer_names``), so the same
guards, the same build and the same comparison apply. The effects come from ``data/mix_chains.flp``: FL's own plug-ins with
starting settings, one chain per insert, found by the insert's name. They are a starting point, not a mix.
"""
from __future__ import annotations

from pathlib import Path

from .flp.build import BUNDLED_FX_BANK as BANK
from .flp.format import MIXER_DEFAULT_VOLUME_RAW, MIXER_SEND_MAX_RAW, FlpError, Project

MAX_SETUPS = 8
MAX_MEMBERS = 32
# kind -> (name of the chain in the bank, name for a new insert)
BUSES = {"drum_bus": "Drum Bus", "vocal_bus": "Vocal Bus", "music_bus": "Music Bus", "bass_bus": "Bass Bus"}
CHAINS = {"vocal_chain": "Vocal Chain", "bass_chain": "Bass Chain", "kick_chain": "Kick Chain", "lead_chain": "Lead Chain"}
SENDS = {"reverb_send": "Reverb Send", "delay_send": "Delay Send"}
KINDS = {**BUSES, **CHAINS, **SENDS}
DEFAULT_SEND_RAW = 5120   # 0.4 of the fader's unity; the caller may give level_raw


class SetupError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _bad(where: str, text: str) -> None:
    raise SetupError("INVALID_ARGUMENT", f"{where}: {text}")


def validate(entries: object) -> list[dict]:
    if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_SETUPS:
        _bad("mix_setup", f"a list of 1..{MAX_SETUPS} setups")
    for n, item in enumerate(entries):
        where = f"mix_setup[{n}]"
        if not isinstance(item, dict) or item.get("kind") not in KINDS:
            _bad(where, f"an object with kind = one of {sorted(KINDS)}")
        extra = set() if item["kind"] in CHAINS else {"bus", "name"}
        if set(item) - {"kind", "inserts"} - extra:
            _bad(where, f"allowed fields are {sorted({'kind', 'inserts'} | extra)}")
        members = item.get("inserts")
        if not isinstance(members, list) or not 1 <= len(members) <= MAX_MEMBERS:
            _bad(f"{where}.inserts", f"a list of 1..{MAX_MEMBERS} objects {{insert, expected_insert_name}}")
        for k, member in enumerate(members):
            allowed = {"insert", "expected_insert_name"} | ({"level_raw"} if item["kind"] in SENDS else set())
            if not isinstance(member, dict) or not {"insert", "expected_insert_name"} <= set(member) <= allowed:
                _bad(f"{where}.inserts[{k}]", f"an object with {sorted(allowed)}")
            if type(member["insert"]) is not int or member["insert"] < 1:
                _bad(f"{where}.inserts[{k}].insert", "an integer >= 1 (not the Master)")
            if not isinstance(member["expected_insert_name"], str):
                _bad(f"{where}.inserts[{k}].expected_insert_name", "text ('' for unnamed)")
            level = member.get("level_raw", DEFAULT_SEND_RAW)
            if type(level) is not int or not 1 <= level <= MIXER_SEND_MAX_RAW:
                _bad(f"{where}.inserts[{k}].level_raw", f"an integer within 1..{MIXER_SEND_MAX_RAW}")
        if len({m["insert"] for m in members}) != len(members):
            _bad(f"{where}.inserts", "an insert appears twice")
        if "bus" in item and (type(item["bus"]) is not int or item["bus"] < 1):
            _bad(f"{where}.bus", "an integer >= 1, a free insert")
        if "name" in item and (not isinstance(item["name"], str) or not item["name"].strip()):
            _bad(f"{where}.name", "non-empty text")
    return entries


def expand(request: dict, project: Project, bank_path: Path | None = None) -> tuple[dict, list[dict]]:
    """``(request without mix_setup, summary)``. Raises ``SetupError``; nothing is written."""
    bank_path = bank_path or BANK
    entries = validate(request["mix_setup"])
    try:
        bank = Project.parse(bank_path.read_bytes())
        mixer = project.mixer_info(include_empty=True)
        donors = {row["name"]: row for row in bank.mixer_info()["inserts"] if row["slots"]}
    except (OSError, FlpError, ValueError) as exc:
        raise SetupError("SETUP_UNAVAILABLE", f"{type(exc).__name__}: {exc}") from exc
    if not mixer["supported"]:
        raise SetupError("UNSUPPORTED_PROJECT", mixer["reason"])
    count = len(project._mixer_blocks()) - 1   # the last block is FL's 'current' insert
    rows = {row["insert"]: row for row in mixer["inserts"] if row["insert"] < count}
    routed = {info.get("mixer_insert", 0) for info in project.channel_info().values() if info.get("type") != 5}
    fed = {send["to_insert"] for row in rows.values() for send in row["sends"]}
    taken = {m["insert"] for item in entries for m in item["inserts"]}
    for key in ("mixer_sends", "mixer_fx_chains", "mixer_fx_slots", "mixer_names", "mixer_params", "mixer_levels", "mixer_slots"):
        for item in request.get(key) or []:
            if isinstance(item, dict):
                taken |= {item[k] for k in ("insert", "to_insert", "target_insert") if type(item.get(k)) is int}

    taken |= {item["mixer_insert"] for item in request.get("instruments") or []
              if isinstance(item, dict) and type(item.get("mixer_insert")) is int}

    def is_free(number: int) -> bool:
        row = rows.get(number)
        return bool(row and number >= 1 and number not in routed | fed | taken and not project.mixer_insert_name(number)
                    and not row["slots"] and [(s["to_insert"], s["level_raw"]) for s in row["sends"]] == [(0, MIXER_DEFAULT_VOLUME_RAW)]
                    and row["volume_raw"] == MIXER_DEFAULT_VOLUME_RAW and not row["pan_raw"] and not row["stereo_separation_raw"]
                    and not row["polarity"] and not row["swap_channels"] and row["slots_enabled"] is not False
                    and not any(band["gain_raw"] for band in row["eq"].values()))

    # buses the caller names are set aside before any insert is chosen automatically
    wished = [item["bus"] for item in entries if "bus" in item]
    if len(set(wished)) != len(wished):
        raise SetupError("INVALID_ARGUMENT", "the same bus is given twice")
    open_wishes = {number for number in wished if is_free(number)}
    taken |= set(wished)

    def new_insert(wish: int | None) -> int:
        if wish is not None:
            if wish not in open_wishes:
                raise SetupError("INSERT_IN_USE", f"insert {wish} is not free (it has a name, a channel, effects or connections)")
            return wish
        last = max([n for n in rows if n in routed | taken] or [0])
        found = next((n for n in range(last + 1, count) if is_free(n)), None) or next((n for n in range(1, count) if is_free(n)), None)
        if found is None:
            raise SetupError("NO_FREE_INSERT", "no free mixer insert was found")
        return found

    sends: dict[tuple[int, int], dict] = {}
    chains, names, summary, bused = [], [], [], {}

    def copy_chain(label: str, target: int, target_name: str) -> list[str]:
        donor = donors.get(label)
        if donor is None:
            raise SetupError("SETUP_UNAVAILABLE", f"the chain {label!r} is missing in {bank_path.name}")
        chains.append({"donor_flp": str(bank_path), "donor_insert": donor["insert"], "expected_donor_insert_name": label,
                       "target_insert": target, "expected_target_insert_name": target_name})
        return [slot["plugin"] for slot in donor["slots"]]

    for item in entries:
        kind, label = item["kind"], KINDS[item["kind"]]
        for member in item["inserts"]:
            number, actual = member["insert"], project.mixer_insert_name(member["insert"])
            if number not in rows or actual != member["expected_insert_name"]:
                raise SetupError("INSERT_IDENTITY_MISMATCH",
                                 f"insert {number} is named {actual!r}, expected {member['expected_insert_name']!r}")
        if kind in CHAINS:
            for member in item["inserts"]:
                number = member["insert"]
                if rows[number]["slots"] or any(c["target_insert"] == number for c in chains):
                    raise SetupError("INSERT_HAS_EFFECTS", f"insert {number} already has effects; they are not replaced")
                plugins = copy_chain(label, number, member["expected_insert_name"])
                summary.append({"kind": kind, "insert": number, "effects": plugins})
            continue
        bus = new_insert(item.get("bus"))
        taken.add(bus)
        plugins = copy_chain(label, bus, "")
        names.append({"insert": bus, "expected_insert_name": "", "new_name": item.get("name", label).strip()})
        for member in item["inserts"]:
            number, name = member["insert"], member["expected_insert_name"]
            common = {"insert": number, "expected_insert_name": name}
            level = member.get("level_raw", DEFAULT_SEND_RAW) if kind in SENDS else MIXER_DEFAULT_VOLUME_RAW
            sends[number, bus] = {**common, "to_insert": bus, "expected_to_insert_name": "", "enabled": True, "level_raw": level,
                                  "expected_before": {"enabled": False}}
            if kind in BUSES:
                if number in bused:
                    raise SetupError("INVALID_ARGUMENT", f"insert {number} is given to two buses")
                master = next((s for s in rows[number]["sends"] if s["to_insert"] == 0 and not s["sidechain_only"]), None)
                if master is None:
                    raise SetupError("NOT_ON_MASTER", f"insert {number} does not go to the Master; it already belongs to another bus")
                bused[number] = bus
                sends[number, 0] = {**common, "to_insert": 0, "expected_to_insert_name": "Master", "enabled": False,
                                    "expected_before": {"enabled": True, "level_raw": master["level_raw"]}}
        summary.append({"kind": kind, "insert": bus, "name": names[-1]["new_name"], "effects": plugins,
                        "from_inserts": [m["insert"] for m in item["inserts"]]})
    out = {key: value for key, value in request.items() if key != "mix_setup"}
    for key, rows_ in (("mixer_fx_chains", chains), ("mixer_sends", list(sends.values())), ("mixer_names", names)):
        if rows_:
            out[key] = [*(request.get(key) or []), *rows_]
    return out, summary
