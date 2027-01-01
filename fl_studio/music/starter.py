"""A first project and its MusicPlan template, made from what FL Studio itself installs: no project of the user is needed.

Drums are factory samples, the instruments are factory presets of FL's own plug-ins, the mixer strips are the ready chains of
``fl_studio/data/mix_chains.flp``. Nothing is taken into the package: every sound is read from the FL Studio of this computer.
"""
from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

from .. import preset_donors
from ..flp import build as flp_build
from ..flp.format import FlpError, Project
from ..sample_paths import SampleError, resolve_sample, wav_info
from . import plan as music_plan
from . import template_scan
from .template_scan import TemplateError

FOLDER = music_plan.USER_TEMPLATE_DIR
DRUMS = r"%FLStudioFactoryData%\Data\Patches\Packs\Drums"
PRESETS = "factory_presets/Generators"
# role: (channel name, mixer insert, its name in mix_chains.flp, its name here, default sound, key range or None for a drum)
ROLES = {
    "kick": ("Kick", 7, "Kick Chain", "Kick Chain", rf"{DRUMS}\Kicks\909 Kick.wav", None),
    "clap": ("Clap", 11, "", "Clap", rf"{DRUMS}\Percussion\909 Clap.wav", None),
    "hat": ("Hat", 12, "", "Hats", rf"{DRUMS}\Hats\909 CH 1.wav", None),
    "open-hat": ("Open hat", 13, "", "Open hat", rf"{DRUMS}\Hats\909 OH.wav", None),
    "bass": ("Bass", 6, "Bass Chain", "Bass Chain", f"{PRESETS}/Harmless/Basses/Bassline GOL", (24, 60)),
    "stabs": ("Chords", 3, "Music Bus", "Music Bus", f"{PRESETS}/Harmless/Keyboards/Tech Chords FG", (36, 96)),
    "pad": ("Pad", 14, "", "Pad", f"{PRESETS}/Harmless/Pads/EpicPad NUC", (36, 96)),
    "lead": ("Lead", 8, "Lead Chain", "Lead Chain", f"{PRESETS}/Harmless/Leads/The Classic 1 GOL", (48, 96)),
}
# Layers, only when a sound is given for them: a second snare, a clean low bass under a dirty one, a bass that answers, a figure, held keys.
# The bundled mixer has 16 tracks, so a layer shares the track of its family; the clean low bass and the figure have their own.
LAYERS = {
    "snare": ("Snare", 11, "Clap", "Clap", None, None),
    "perc": ("Perc", 12, "Hats", "Hats", None, None),
    "sub": ("Sub", 15, "", "Sub", None, (20, 52)),
    "bass-2": ("Bass 2", 6, "Bass Chain", "Bass Chain", None, (24, 72)),
    "arp": ("Arp", 16, "", "Arp", None, (36, 108)),
    "keys": ("Keys", 3, "Music Bus", "Music Bus", None, (36, 96)),
}
ALL = {**ROLES, **LAYERS}


def _drum(project: Project, bank: Project, role: str, sample: str, root: Path) -> str:
    name, insert = ALL[role][:2]
    try:
        path, text = resolve_sample(sample, root)
        wav_info(path)
        project.clone_channel_from(bank, 0, name=name, mixer_insert=insert, sample_path=text)
    except SampleError as exc:
        raise TemplateError(exc.code, f"sounds.{role}: {exc.message}") from exc
    return path.name


def _instrument(project: Project, role: str, preset: str, root: Path) -> str:
    name, insert = ALL[role][:2]
    try:
        events, kind = preset_donors.read_preset(preset, root)
        if kind != "generator":
            raise TemplateError("PRESET_WRONG_KIND", f"sounds.{role}: this preset is for an effect")
        donor = Project.parse(preset_donors.donor_bytes(events, kind, project))
    except preset_donors.PresetDonorError as exc:
        raise TemplateError(exc.code, f"sounds.{role}: {exc.message}") from exc
    index = project.clone_channel_from(donor, preset_donors.CHANNEL, name=name, mixer_insert=insert)
    return project.channel_wrapped_plugin(index) or project.channel_plugin_name(index) or ""


def make(template_id: object, root: Path, bpm: float = 128, sounds: dict | None = None) -> dict:
    """Write ``templates/<id>.flp`` and its descriptor; never overwrites. ``sounds``: {role: preset id, or .wav path for a drum};
    the roles of LAYERS are added only when they are named here."""
    root = Path(root).resolve()
    if not isinstance(template_id, str) or not music_plan.TEMPLATE_ID.fullmatch(template_id) or len(template_id) > 40:
        raise TemplateError("INVALID_TEMPLATE_ID", "id must match [a-z0-9][a-z0-9-]* and have at most 40 characters")
    chosen = {} if sounds is None else sounds
    if not isinstance(chosen, dict) or set(chosen) - set(ALL) or not all(isinstance(v, str) and v.strip() for v in chosen.values()):
        raise TemplateError("INVALID_ARGUMENT", f"sounds is {{role: preset id or .wav path}}; roles: {', '.join(ROLES)}, and as layers {', '.join(LAYERS)}")
    wanted = {role: row for role, row in ALL.items() if role in ROLES or role in chosen}
    folder = (root / FOLDER).resolve()
    if not folder.is_relative_to(root):
        raise TemplateError("PATH_OUTSIDE_WORKSPACE", "the folder for templates leaves the workspace")
    target = folder / f"{template_id}.flp"
    if target.exists() or music_plan.find_template(template_id, root) is not None:
        raise TemplateError("DESCRIPTOR_EXISTS", f"a template with id {template_id!r} already exists; choose another id, nothing is overwritten")
    data = flp_build.BUNDLED_FX_BANK.read_bytes()
    bank, project = Project.parse(data), Project.parse(data)
    at = next(i for i in range(*bank._channel_span(0)) if bank.events[i][0] == 170)
    bank.events.insert(at, (196, b"\0\0"))      # the empty Sampler has no entry for a sample; FL writes it here
    used, roles = {}, {}
    try:
        project.set_tempo(bpm)
        project.set_song_mode()
        for role, (name, insert, old, new, default, keys) in wanted.items():
            sound = chosen.get(role, default)
            if new != old:
                project.set_mixer_insert_name(insert, new, expected_name=old)
            what = _drum(project, bank, role, sound, root) if keys is None else _instrument(project, role, sound, root)
            used[role] = {"sound": sound, "sample" if keys is None else "plugin": what}
            roles[role] = {"channel": project.channels - 1, "channel_name": name, "insert": insert, "insert_name": new,
                           "pattern_slot": None, "track": len(roles) + 1,
                           **({"kind": "drum", "key": template_scan.DRUM_KEY} if keys is None
                              else {"kind": "pitched", "key_min": keys[0], "key_max": keys[1]})}
        out = project.serialize()
        if [row["name"] for row in Project.parse(out).channel_info().values()][1:] != [row[0] for row in wanted.values()]:
            raise TemplateError("SAVE_VERIFY_FAILED", "the new project does not read back")
    except FlpError as exc:
        raise TemplateError("FLP_UNSUPPORTED", str(exc)) from exc
    folder.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=folder, suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(out)
        try:
            os.link(temporary, target)          # refuses an existing file, unlike a rename
        except FileExistsError:
            raise TemplateError("DESCRIPTOR_EXISTS", f"{target.name} already exists; nothing is overwritten") from None
        except OSError:                         # a drive without hard links
            with target.open("xb") as file:
                try:
                    file.write(out)
                except OSError:
                    file.close()
                    target.unlink()
                    raise
    finally:
        Path(temporary).unlink(missing_ok=True)
    try:
        saved = template_scan.save(target, template_id, root, roles)
    except (TemplateError, OSError):
        if hashlib.sha256(target.read_bytes()).digest() == hashlib.sha256(out).digest():
            target.unlink()                     # only the file written a moment ago
        raise
    return {"id": template_id, "template": saved["path"], "flp": target.relative_to(root).as_posix(), "bpm": saved["descriptor"]["bpm"],
            "roles": saved["descriptor"]["roles"], "sounds": used, "written": True,
            **({"not_named_by_you": rest} if (rest := [role for role in ("bass", "stabs", "pad", "lead") if role not in chosen]) else {}), "test_build_ok": saved["dry_run"]["ok"],
            "note": "Not listened to. Roles in not_named_by_you have an ordinary factory sound: leave them out of the plan or name a sound. The plug-ins must belong to the "
                    "user's edition of FL Studio. In a plan write \"template\": \"" + template_id + "\"."}
