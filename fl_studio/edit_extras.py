"""What ``fl_edit_project`` can change besides notes and clips: channel and mixer levels, sampler samples, instruments
cloned from a donor FLP and mixer volume automation (docs/EDIT-LOOP.md).

The builder does the edit. The difference check does not trust its report: ``baseline`` applies the requested changes
(and only them) to a second copy of the saved version, and the edited file is then compared with that baseline by the
same rule as a plain note edit, so anything else that differs is refused.
"""
from __future__ import annotations

from pathlib import Path

import struct

from . import preset_donors
from .flp import build as flp_build, format as flp_format
from .flp.verify import level_differences
from .sample_paths import SampleError, resolve_sample

# request field -> (required keys, optional keys, maximum entries)
FIELDS = {
    "clear_patterns": (
        {"pattern", "expected_name", "expected_note_count"},
        {"channel", "expected_channel_name", "remove_automation"},
        32,
    ),
    "delete_patterns": (
        {"pattern", "expected_name"},
        {"remove_clips", "remove_automation"},
        32,
    ),
    "delete_channels": (
        {"channel", "expected_name"},
        {"remove_notes", "remove_clips", "remove_automation", "remove_from_layer"},
        32,
    ),
    "channel_groups": (
        {"action"},
        {"name", "group", "expected_group_name", "new_name", "channel", "expected_channel_name"},
        64,
    ),
    "layer_create": (
        {"name", "donor_flp", "donor_channel", "expected_donor_channel_name"},
        {"donor_sha256", "group", "expected_group_name", "children", "expected_child_names"},
        16,
    ),
    "layer_children": (
        {"action", "channel", "expected_name", "children"},
        {"expected_children", "expected_child_names"},
        64,
    ),
    "channel_levels": ({"channel_name", "level"}, set(), 64),
    "channel_params": (
        {"channel", "expected_channel_name", "expected_before"},
        {"filter_cutoff_raw", "filter_resonance_raw"},
        64,
    ),
    "channel_envelopes": (
        {"channel", "expected_channel_name", "expected_before"},
        {"envelope"} | set(flp_format.CHANNEL_ENVELOPE_FIELDS),
        64,
    ),
    "channel_samples": ({"channel_name", "sample"}, set(), 64),
    "channel_sampler": ({"channel_name"}, set(flp_format.SAMPLER_SETTINGS), 64),
    "channel_presets": ({"channel_name", "donor_flp", "donor_channel"}, {"donor_sha256"}, 64),
    "mixer_levels": ({"insert", "expected_insert_name", "level"}, set(), 64),
    "mixer_slots": (
        {"insert", "expected_insert_name", "slot", "expected_plugin", "mix_raw"},
        {"allow_master"},
        64,
    ),
    "mixer_params": (
        {"insert", "expected_insert_name", "expected_before"},
        {"volume_raw", "pan_raw", "stereo_separation_raw", "polarity", "swap_channels", "slots_enabled", "eq", "allow_master"},
        64,
    ),
    "mixer_sends": (
        {"insert", "to_insert", "expected_insert_name", "expected_to_insert_name", "enabled", "expected_before"},
        {"level_raw"},
        64,
    ),
    "mixer_fx_chains": (
        {"donor_flp", "donor_insert", "expected_donor_insert_name", "target_insert", "expected_target_insert_name"},
        {"donor_sha256", "allow_master", "replace_chain", "copy_eq", "copy_stereo_separation", "allow_wrappers"},
        16,
    ),
    "mixer_names": ({"insert", "expected_insert_name", "new_name"}, set(), 64),
    "mixer_inputs": ({"insert", "expected_insert_name", "expected_input", "record_input"}, set(), 64),
    "playlist_tracks": ({"track", "expected_name"}, set(flp_format.PLAYLIST_TRACK_FIELDS), 64),
    "mixer_fx_slots": (
        {"action"},
        {
            "insert", "expected_insert_name", "slot", "expected_plugin",
            "from_slot", "to_slot", "swap", "expected_to_plugin",
            "donor_flp", "donor_sha256", "donor_insert", "expected_donor_insert_name",
            "donor_slot", "expected_donor_plugin", "target_insert", "expected_target_insert_name",
            "target_slot", "replace_slot", "expected_target_plugin",
            "allow_master", "allow_wrappers",
        },
        32,
    ),
    "instruments": ({"name", "donor_flp", "donor_channel", "expected_donor_channel_name"},
                    {"donor_sha256", "mixer_insert"}, 16),
    "automation": ({"insert", "expected_insert_name", "points"}, {"curve"}, 16),
    "automation_clips": ({"channel", "expected_name", "points"}, set(), 32),
    "new_automation_clips": (
        {"name", "donor_flp", "donor_channel", "expected_donor_channel_name",
         "target", "points", "track", "bar_start", "bars"},
        {"donor_sha256", "allow_master"},
        16,
    ),
    "audio_clips": ({"name", "sample", "places"}, {"mixer_insert", "source_bpm", "pitch_semitones", "stretch_mode"}, 32),
    "markers": (
        {"action"},
        {"bar", "ticks", "numerator", "denominator", "name", "expected_name", "new_name", "new_bar", "new_ticks"},
        64,
    ),
}
EXTRA_REQUEST_FIELDS = set(FIELDS) | {"automation_lane", "tempo_bpm"}


class ExtraError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


def has_extras(request: dict) -> bool:
    return any(request.get(key) for key in FIELDS) or "tempo_bpm" in request


def validate(request: dict) -> None:
    """Shape checks (values are checked by the builder). Raises ``ExtraError``."""
    def bad(message: str) -> None:
        raise ExtraError("INVALID_ARGUMENT", message)

    try:
        request = preset_donors.placeholder(request)   # a "preset" stands for the donor fields it is turned into later
    except preset_donors.PresetDonorError as exc:
        raise ExtraError(exc.code, exc.message) from exc
    if "tempo_bpm" in request:
        bpm = request["tempo_bpm"]
        if isinstance(bpm, bool) or not isinstance(bpm, (int, float)) or not 10 <= bpm <= 522:
            bad("request.tempo_bpm: a number within 10..522")
    for field, (required, optional, maximum) in FIELDS.items():
        if field not in request:
            continue
        entries = request[field]
        if not isinstance(entries, list) or len(entries) > maximum:
            bad(f"request.{field}: a list of at most {maximum} entries")
        for position, item in enumerate(entries):
            where = f"request.{field}[{position}]"
            if not isinstance(item, dict) or set(item) - required - optional or not required <= set(item):
                bad(f"{where}: an object with {sorted(required)}" + (f", optional {sorted(optional)}" if optional else ""))
            for key in ("channel_name", "sample", "name", "new_name", "donor_flp", "expected_donor_channel_name",
                        "donor_sha256", "expected_plugin", "expected_donor_plugin"):
                if key in item and (not isinstance(item[key], str) or not item[key]):
                    bad(f"{where}.{key}: non-empty text")
            if field == "playlist_tracks" and (type(item["track"]) is not int or not 1 <= item["track"] <= 500):
                bad(f"{where}.track: an integer within 1..500")
            for key in ("insert", "to_insert", "donor_channel", "mixer_insert", "donor_insert", "target_insert",
                        "slot", "from_slot", "to_slot", "donor_slot", "target_slot", "mix_raw", "volume_raw",
                        "level_raw", "channel", "group", "ticks", "new_ticks", "filter_cutoff_raw", "filter_resonance_raw",
                        "expected_note_count",
                        "predelay", "attack", "hold", "decay", "sustain", "release",
                        "lfo_predelay", "lfo_attack", "lfo_speed", "lfo_shape"):
                if key in item and (type(item[key]) is not int or item[key] < 0):
                    bad(f"{where}.{key}: an integer >= 0")
            if "pattern" in item and (type(item["pattern"]) is not int or item["pattern"] < 1):
                bad(f"{where}.pattern: an integer >= 1")
            for key in ("pan_raw", "stereo_separation_raw", "amount", "lfo_amount",
                        "attack_tension", "decay_tension", "release_tension"):
                if key in item and type(item[key]) is not int:
                    bad(f"{where}.{key}: an integer")
            for key in ("expected_donor_insert_name", "expected_target_insert_name", "expected_to_insert_name",
                        "expected_insert_name", "expected_name", "expected_channel_name", "expected_group_name"):
                if key in item and not isinstance(item[key], str):
                    bad(f"{where}.{key}: text ('' for unnamed)")
            for key in ("allow_master", "allow_wrappers", "replace_chain", "replace_slot", "swap",
                        "copy_eq", "copy_stereo_separation", "enabled", "remove_clips", "remove_notes",
                        "remove_automation", "remove_from_layer", "polarity", "swap_channels", "slots_enabled"):
                if key in item and not isinstance(item[key], bool):
                    bad(f"{where}.{key}: a boolean")
            if field == "layer_create":
                if ("group" in item) != ("expected_group_name" in item):
                    bad(f"{where}: group and expected_group_name must be given together")
                if "children" in item:
                    kids = item["children"]
                    if not isinstance(kids, list) or any(type(c) is not int or c < 0 for c in kids):
                        bad(f"{where}.children: a list of integers >= 0")
                    if len(kids) != len(set(kids)):
                        bad(f"{where}.children: duplicate channel indices")
                if "expected_child_names" in item:
                    ecn = item["expected_child_names"]
                    if not isinstance(ecn, list) or any(not isinstance(n, str) for n in ecn):
                        bad(f"{where}.expected_child_names: a list of strings")
                    if len(ecn) != len(item.get("children", [])):
                        bad(f"{where}.expected_child_names: length must match children")
            if field == "layer_children":
                if item.get("action") not in ("add", "remove", "set"):
                    bad(f"{where}.action: must be 'add', 'remove' or 'set'")
                kids = item.get("children")
                if not isinstance(kids, list) or any(type(c) is not int or c < 0 for c in kids):
                    bad(f"{where}.children: a list of integers >= 0")
                if len(kids) != len(set(kids)):
                    bad(f"{where}.children: duplicate channel indices")
                if "expected_children" in item:
                    ec = item["expected_children"]
                    if not isinstance(ec, list) or any(type(c) is not int or c < 0 for c in ec):
                        bad(f"{where}.expected_children: a list of integers >= 0")
                if "expected_child_names" in item:
                    ecn = item["expected_child_names"]
                    if not isinstance(ecn, list) or any(not isinstance(n, str) for n in ecn):
                        bad(f"{where}.expected_child_names: a list of strings")
                    if len(ecn) != len(kids):
                        bad(f"{where}.expected_child_names: length must match children")
            if field == "channel_groups":
                action = item.get("action")
                if action == "add":
                    if set(item) != flp_build.CHANNEL_GROUP_ADD_FIELDS:
                        bad(f"{where}: action 'add' requires {sorted(flp_build.CHANNEL_GROUP_ADD_FIELDS)}")
                    try:
                        flp_format.validate_channel_group_name(item["name"])
                    except flp_format.FlpError as exc:
                        bad(f"{where}.name: {exc}")
                elif action == "rename":
                    if set(item) != flp_build.CHANNEL_GROUP_RENAME_FIELDS:
                        bad(f"{where}: action 'rename' requires {sorted(flp_build.CHANNEL_GROUP_RENAME_FIELDS)}")
                    try:
                        flp_format.validate_channel_group_name(item["new_name"])
                    except flp_format.FlpError as exc:
                        bad(f"{where}.new_name: {exc}")
                elif action == "assign":
                    if set(item) != flp_build.CHANNEL_GROUP_ASSIGN_FIELDS:
                        bad(f"{where}: action 'assign' requires {sorted(flp_build.CHANNEL_GROUP_ASSIGN_FIELDS)}")
                else:
                    bad(f"{where}.action: must be 'add', 'rename' or 'assign' (deleting groups is not supported)")
            if field == "channel_sampler":
                try:
                    flp_format.check_sampler_settings({key: value for key, value in item.items() if key != "channel_name"})
                except flp_format.FlpError as exc:
                    bad(f"{where}: {exc}")
            if field == "markers":
                action = item.get("action")
                keys = set(item)
                if action == "add":
                    if keys - {"bar", "ticks"} != flp_build.MARKER_ADD_BASE:
                        bad(f"{where}: action 'add' requires action, name and bar|ticks")
                elif action == "add_time_signature":
                    if keys - {"bar", "ticks"} != flp_build.MARKER_METER_BASE:
                        bad(f"{where}: action 'add_time_signature' requires action, numerator, denominator and bar|ticks")
                    if type(item["numerator"]) is not int or not 1 <= item["numerator"] <= 16 \
                            or type(item["denominator"]) is not int or item["denominator"] not in (2, 4, 8, 16):
                        bad(f"{where}: numerator is 1..16, denominator 2, 4, 8 or 16")
                elif action == "rename":
                    if keys - {"bar", "ticks"} != flp_build.MARKER_RENAME_BASE:
                        bad(f"{where}: action 'rename' requires action, expected_name, new_name and bar|ticks")
                elif action == "move":
                    if keys - {"bar", "ticks", "new_bar", "new_ticks"} != flp_build.MARKER_MOVE_BASE:
                        bad(f"{where}: action 'move' requires action, expected_name, bar|ticks and new_bar|new_ticks")
                    if ("new_bar" in item) == ("new_ticks" in item):
                        bad(f"{where}: specify exactly one of 'new_bar' or 'new_ticks'")
                elif action == "delete":
                    if keys - {"bar", "ticks"} != flp_build.MARKER_DELETE_BASE:
                        bad(f"{where}: action 'delete' requires action, expected_name and bar|ticks")
                else:
                    bad(f"{where}.action: must be 'add', 'add_time_signature', 'rename', 'move' or 'delete'")
                if ("bar" in item) == ("ticks" in item):
                    bad(f"{where}: specify exactly one of 'bar' or 'ticks'")
                for bkey in ("bar", "new_bar"):
                    if bkey in item:
                        val = item[bkey]
                        if isinstance(val, bool) or not isinstance(val, (int, float)) or val < 1:
                            bad(f"{where}.{bkey}: a number >= 1")
                for nkey in ("name", "new_name"):
                    if nkey in item:
                        try:
                            flp_format.validate_marker_name(item[nkey])
                        except flp_format.FlpError as exc:
                            bad(f"{where}.{nkey}: {exc}")
            if field == "audio_clips":
                if not isinstance(item["name"], str) or not isinstance(item["sample"], str) or not isinstance(item["places"], list) \
                        or not item["places"] or any(not isinstance(p, dict) for p in item["places"]):
                    bad(f"{where}: name and sample are text, places is a list of {{track, bar_start, bars, source_start_s?}}")
                for k, place in enumerate(item["places"]):
                    if set(place) - {"track", "bar_start", "bars", "source_start_s"} or not {"track", "bar_start", "bars"} <= set(place) \
                            or type(place["track"]) is not int or place["track"] < 1 \
                            or any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in place.values()) \
                            or place["bar_start"] < 1 or place["bars"] <= 0 or place.get("source_start_s", 0) < 0:
                        bad(f"{where}.places[{k}]: {{track >= 1, bar_start >= 1, bars > 0, source_start_s? >= 0}}")
            if field == "new_automation_clips":
                if type(item["track"]) is not int or item["track"] < 1:
                    bad(f"{where}.track: an integer >= 1")
                for nkey in ("bar_start", "bars"):
                    if isinstance(item[nkey], bool) or not isinstance(item[nkey], (int, float)):
                        bad(f"{where}.{nkey}: a number")
                if item["bar_start"] < 1 or item["bars"] <= 0:
                    bad(f"{where}: bar_start must be >= 1 and bars must be > 0")
                if not isinstance(item["target"], dict) or not isinstance(item["target"].get("kind"), str):
                    bad(f"{where}.target: an object with 'kind'")
            if field == "mixer_fx_slots":
                action = item.get("action")
                if action == "remove":
                    req, opt = flp_build.FX_SLOT_REMOVE_REQUIRED, flp_build.FX_SLOT_REMOVE_OPTIONAL
                elif action == "move":
                    req, opt = flp_build.FX_SLOT_MOVE_REQUIRED, flp_build.FX_SLOT_MOVE_OPTIONAL
                elif action == "add":
                    req, opt = flp_build.FX_SLOT_ADD_REQUIRED - {"donor_sha256"}, flp_build.FX_SLOT_ADD_OPTIONAL | {"donor_sha256"}
                else:
                    bad(f"{where}.action: must be 'remove', 'move' or 'add'")
                if set(item) - req - opt or not req <= set(item):
                    bad(f"{where}: action {action!r} requires {sorted(req)}, optional {sorted(opt)}")
                for opt_txt in ("expected_to_plugin", "expected_target_plugin"):
                    if opt_txt in item and item[opt_txt] is not None and not isinstance(item[opt_txt], str):
                        bad(f"{where}.{opt_txt}: text")
            if field == "clear_patterns":
                if "expected_channel_name" in item and "channel" not in item:
                    bad(f"{where}.expected_channel_name: requires channel")
                if item.get("remove_automation") and "channel" in item:
                    bad(f"{where}.remove_automation: only for a whole pattern; clearing one channel leaves recorded automation")
            if field == "channel_params":
                wanted_keys = {k for k in ("filter_cutoff_raw", "filter_resonance_raw") if k in item}
                if not wanted_keys:
                    bad(f"{where}: requires at least one of filter_cutoff_raw or filter_resonance_raw")
                exp_before = item["expected_before"]
                if not isinstance(exp_before, dict) or set(exp_before) != wanted_keys:
                    bad(f"{where}.expected_before: must be an object with {sorted(wanted_keys)}")
                for k in wanted_keys:
                    if type(exp_before[k]) is not int:
                        bad(f"{where}.expected_before.{k}: an integer")
            if field == "channel_envelopes":
                if "envelope" in item and (
                    not isinstance(item["envelope"], str)
                    or item["envelope"] not in flp_format.CHANNEL_ENVELOPE_NAMES
                ):
                    bad(f"{where}.envelope: must be one of {list(flp_format.CHANNEL_ENVELOPE_NAMES)}")
                wanted_keys = {k for k in flp_format.CHANNEL_ENVELOPE_FIELDS if k in item}
                if not wanted_keys:
                    bad(f"{where}: requires at least one of {list(flp_format.CHANNEL_ENVELOPE_FIELDS)}")
                exp_before = item["expected_before"]
                if not isinstance(exp_before, dict) or set(exp_before) != wanted_keys:
                    bad(f"{where}.expected_before: must be an object with {sorted(wanted_keys)}")
                for k in wanted_keys:
                    if k == "enabled":
                        if type(exp_before[k]) is not bool:
                            bad(f"{where}.expected_before.enabled: a boolean")
                    elif type(exp_before[k]) is not int:
                        bad(f"{where}.expected_before.{k}: an integer")
            if field == "mixer_params":
                wanted_keys = {k for k in ("volume_raw", "pan_raw", "stereo_separation_raw", "polarity",
                                           "swap_channels", "slots_enabled", "eq") if k in item}
                if not wanted_keys:
                    bad(f"{where}: requires at least one of volume_raw, pan_raw, stereo_separation_raw, polarity, swap_channels, slots_enabled or eq")
                exp_before = item["expected_before"]
                if not isinstance(exp_before, dict) or set(exp_before) != wanted_keys:
                    bad(f"{where}.expected_before: must be an object with {sorted(wanted_keys)}")
                for k in ("volume_raw", "pan_raw", "stereo_separation_raw"):
                    if k in wanted_keys and type(exp_before[k]) is not int:
                        bad(f"{where}.expected_before.{k}: an integer")
                for k in ("polarity", "swap_channels", "slots_enabled"):
                    if k in wanted_keys and type(exp_before[k]) is not bool:
                        bad(f"{where}.expected_before.{k}: a boolean")
                if "eq" in item:
                    eq_obj = item["eq"]
                    if not isinstance(eq_obj, dict) or not eq_obj:
                        bad(f"{where}.eq: a non-empty object")
                    if set(eq_obj) - set(flp_format.MIXER_EQ_BANDS):
                        bad(f"{where}.eq: bands must be in {list(flp_format.MIXER_EQ_BANDS)}")
                    exp_eq = exp_before["eq"]
                    if not isinstance(exp_eq, dict) or set(exp_eq) != set(eq_obj):
                        bad(f"{where}.expected_before.eq: must match bands {sorted(eq_obj)}")
                    for band, spec in eq_obj.items():
                        if not isinstance(spec, dict) or not spec:
                            bad(f"{where}.eq.{band}: a non-empty object")
                        if set(spec) - {"gain_raw", "freq_raw", "width_raw"}:
                            bad(f"{where}.eq.{band}: allowed fields are ['freq_raw', 'gain_raw', 'width_raw']")
                        exp_band = exp_eq[band]
                        if not isinstance(exp_band, dict) or set(exp_band) != set(spec):
                            bad(f"{where}.expected_before.eq.{band}: must match {sorted(spec)}")
                        for fk, fv in spec.items():
                            if type(fv) is not int or type(exp_band[fk]) is not int:
                                bad(f"{where}.eq.{band}.{fk} and expected_before must be integers")
            if field == "mixer_sends":
                if not item["enabled"] and "level_raw" in item:
                    bad(f"{where}.level_raw: omit when enabled is false")
                exp_before = item["expected_before"]
                if (not isinstance(exp_before, dict) or "enabled" not in exp_before
                        or set(exp_before) - {"enabled", "level_raw"}
                        or not isinstance(exp_before["enabled"], bool)):
                    bad(f"{where}.expected_before: {{enabled: bool, level_raw?: int | null}}")
        if field == "mixer_slots":
            values = [(item["insert"], item["slot"]) for item in entries]
            if len(values) != len(set(values)):
                bad("request.mixer_slots: (insert, slot) appears twice")
        elif field == "mixer_sends":
            values = [(item["insert"], item["to_insert"]) for item in entries]
            if len(values) != len(set(values)):
                bad("request.mixer_sends: (insert, to_insert) appears twice")
        elif field == "clear_patterns":
            values = [(item["pattern"], item.get("channel")) for item in entries]
            if len(values) != len(set(values)):
                bad("request.clear_patterns: (pattern, channel) appears twice")
            whole_p = {p for p, c in values if c is None}
            ch_p = {p for p, c in values if c is not None}
            if whole_p & ch_p:
                bad(f"request.clear_patterns: pattern(s) {sorted(whole_p & ch_p)} cannot combine whole-pattern and single-channel clears")
        elif field == "channel_envelopes":
            values = [(item["channel"], item.get("envelope", "volume")) for item in entries]
            if len(values) != len(set(values)):
                bad("request.channel_envelopes: (channel, envelope) appears twice")
        elif field in ("mixer_fx_slots", "markers", "channel_groups", "layer_children"):
            pass
        elif field == "layer_create":
            names_cf = [item["name"].casefold() for item in entries]
            if len(names_cf) != len(set(names_cf)):
                bad("request.layer_create: name appears twice")
        else:
            key = {"delete_patterns": "pattern", "delete_channels": "channel",
                   "automation_clips": "channel", "new_automation_clips": "name", "audio_clips": "name",
                   "channel_levels": "channel_name", "channel_params": "channel", "channel_samples": "channel_name", "channel_sampler": "channel_name", "channel_presets": "channel_name",
                   "mixer_levels": "insert", "mixer_params": "insert", "mixer_names": "insert", "mixer_inputs": "insert", "playlist_tracks": "track", "mixer_fx_chains": "target_insert",
                   "instruments": "name", "automation": "insert"}[field]
            values = [item[key] for item in entries]
            if len(values) != len(set(values)):
                bad(f"request.{field}: {key} appears twice")
    levelled = {item["insert"] for item in request.get("mixer_levels", [])}
    param_vol = {item["insert"] for item in request.get("mixer_params", []) if "volume_raw" in item}
    automated = {item["insert"] for item in request.get("automation", [])}
    if levelled & automated:
        bad("request: one mixer insert cannot be levelled and automated in the same edit")
    if param_vol & levelled:
        bad("request: one mixer insert cannot use both mixer_levels and mixer_params.volume_raw")
    if param_vol & automated:
        bad("request: one mixer insert cannot set mixer_params.volume_raw and automate volume in the same edit")
    cleared = {item["pattern"] for item in request.get("clear_patterns", [])}
    deleted = {item["pattern"] for item in request.get("delete_patterns", [])}
    if cleared & deleted:
        bad(f"request: pattern(s) {sorted(cleared & deleted)} cannot be both cleared and deleted")
    if cleared:
        for item in request.get("patterns", []):
            if isinstance(item, dict) and item.get("replace_pattern") in cleared:
                bad(f"request: pattern {item['replace_pattern']} cannot be both cleared and replaced")
    if deleted:
        for item in request.get("patterns", []):
            if isinstance(item, dict) and item.get("replace_pattern") in deleted:
                bad(f"request: pattern {item['replace_pattern']} cannot be both replaced and deleted")
        for clip in request.get("clips", []):
            if isinstance(clip, dict) and type(clip.get("pattern")) is int and clip["pattern"] in deleted:
                bad(f"request: pattern {clip['pattern']} cannot be deleted while clips reference it")
    if request.get("delete_channels"):
        for conflict in ("patterns", "clear_patterns", "channel_groups", "layer_create", "layer_children", "instruments", "channel_levels", "channel_params", "channel_envelopes", "channel_samples", "channel_sampler", "channel_presets", "automation_clips",
                         "new_automation_clips", "audio_clips"):
            if request.get(conflict):
                bad(f"request: delete_channels cannot be combined with {conflict} in the same edit")
    new_auto_names = {item["name"].casefold() for item in request.get("new_automation_clips", [])}
    inst_names = {item["name"].casefold() for item in request.get("instruments", [])}
    layer_names = {item["name"].casefold() for item in request.get("layer_create", [])}
    if {item["name"].casefold() for item in request.get("audio_clips", [])} & (new_auto_names | inst_names | layer_names):
        bad("request: audio_clips name clashes with another new channel")
    if new_auto_names & inst_names:
        bad("request: new_automation_clips name clashes with instruments name")
    if layer_names & inst_names:
        bad("request: layer_create name clashes with instruments name")
    if layer_names & new_auto_names:
        bad("request: layer_create name clashes with new_automation_clips name")
    auto_vol_inserts = {
        item["target"]["insert"] for item in request.get("new_automation_clips", [])
        if isinstance(item.get("target"), dict) and item["target"].get("kind") == "mixer_volume"
    }
    if auto_vol_inserts & (levelled | param_vol | automated):
        bad("request: one mixer insert cannot combine mixer_volume new_automation_clips with "
            "mixer_levels, mixer_params.volume_raw or automation")
    targets = [item["target"] for item in request.get("new_automation_clips", []) if isinstance(item.get("target"), dict)]
    fcut_edits = {item["channel"] for item in request.get("channel_params", []) if "filter_cutoff_raw" in item}
    if fcut_edits & {target.get("channel") for target in targets if target.get("kind") == "channel_filter_cutoff"}:
        bad("request: one channel cannot combine a channel_filter_cutoff new_automation_clips with channel_params.filter_cutoff_raw")
    fres_edits = {item["channel"] for item in request.get("channel_params", []) if "filter_resonance_raw" in item}
    if fres_edits & {target.get("channel") for target in targets if target.get("kind") == "channel_filter_resonance"}:
        bad("request: one channel cannot combine a channel_filter_resonance new_automation_clips with channel_params.filter_resonance_raw")
    pan_edits = {item["insert"] for item in request.get("mixer_params", []) if "pan_raw" in item}
    if pan_edits & {target.get("insert") for target in targets if target.get("kind") == "mixer_pan"}:
        bad("request: one mixer insert cannot combine a mixer_pan new_automation_clips with mixer_params.pan_raw")
    mix_edits = {(item["insert"], item["slot"]) for item in request.get("mixer_slots", [])}
    if mix_edits & {(target.get("insert"), target.get("slot")) for target in targets if target.get("kind") == "mixer_slot_mix"}:
        bad("request: one effect slot cannot combine a mixer_slot_mix new_automation_clips with mixer_slots")
    chain_targets = {item["target_insert"] for item in request.get("mixer_fx_chains", [])}
    slot_targets = {
        (item["target_insert"] if item["action"] == "add" else item["insert"])
        for item in request.get("mixer_fx_slots", [])
    }
    if chain_targets & slot_targets:
        bad("request: one mixer insert cannot mix mixer_fx_chains and mixer_fx_slots in the same edit")
    new_names = {item["name"] for item in request.get("instruments", [])}
    for field in ("channel_levels", "channel_samples", "channel_sampler", "channel_presets"):
        if new_names & {item["channel_name"] for item in request.get(field, [])}:
            bad(f"request.{field}: applies to existing channels only, not to a new instrument")
    lane = request.get("automation_lane")
    if bool(request.get("automation")) != ("automation_lane" in request):
        bad("request.automation and request.automation_lane are given together")
    if lane is not None:
        if not isinstance(lane, dict) or set(lane) - {"bars", "track", "name"} or not {"bars", "track"} <= set(lane):
            bad("request.automation_lane: {bars, track (an empty, unnamed playlist track), name?}")
        if type(lane["track"]) is not int or lane["track"] < 1:
            bad("request.automation_lane.track: an integer >= 1")
        if lane["track"] in [clip.get("track") for clip in request.get("clips", []) if isinstance(clip, dict)]:
            bad("request.automation_lane.track: the lane needs its own track")


def plan_fields(request: dict, flp: flp_format.Project, index_of, root: Path) -> dict:
    """The builder plan fields for the extras of ``request`` against ``flp``. ``index_of(name)`` gives the channel
    index of an existing generator channel; ``root`` is the workspace. Raises ``ExtraError``."""
    out: dict = {}
    if "tempo_bpm" in request:
        out["tempo_bpm"] = request["tempo_bpm"]
    if request.get("clear_patterns"):
        out["clear_patterns"] = [dict(item) for item in request["clear_patterns"]]
    if request.get("delete_patterns"):
        out["delete_patterns"] = [dict(item) for item in request["delete_patterns"]]
    if request.get("delete_channels"):
        out["delete_channels"] = [dict(item) for item in request["delete_channels"]]
    if request.get("channel_groups"):
        out["channel_groups"] = [dict(item) for item in request["channel_groups"]]
    if request.get("automation_clips"):
        out["automation_clips"] = [dict(item) for item in request["automation_clips"]]
    if request.get("channel_levels"):
        out["channel_levels"] = [{"channel": index_of(item["channel_name"]),
                                  "expected_channel_name": item["channel_name"], "level": item["level"]}
                                 for item in request["channel_levels"]]
    if request.get("channel_params"):
        out["channel_params"] = [
            {**item, "expected_before": dict(item["expected_before"])}
            for item in request["channel_params"]
        ]
    if request.get("channel_envelopes"):
        out["channel_envelopes"] = [
            {**item, "expected_before": dict(item["expected_before"])}
            for item in request["channel_envelopes"]
        ]
    if request.get("channel_samples"):
        out["channel_samples"] = [{"channel": index_of(item["channel_name"]),
                                   "expected_channel_name": item["channel_name"], "sample": item["sample"]}
                                  for item in request["channel_samples"]]
    if request.get("mixer_levels"):
        out["mixer_levels"] = [dict(item) for item in request["mixer_levels"]]
    if request.get("mixer_slots"):
        out["mixer_slots"] = [dict(item) for item in request["mixer_slots"]]
    if request.get("mixer_params"):
        out["mixer_params"] = [
            {
                **item,
                **({"eq": {b: dict(v) for b, v in item["eq"].items()}} if "eq" in item else {}),
                "expected_before": {
                    **item["expected_before"],
                    **({"eq": {b: dict(v) for b, v in item["expected_before"]["eq"].items()}}
                       if "eq" in item["expected_before"] else {}),
                },
            }
            for item in request["mixer_params"]
        ]
    if request.get("mixer_sends"):
        out["mixer_sends"] = [
            {**item, "expected_before": dict(item["expected_before"])}
            for item in request["mixer_sends"]
        ]
    if request.get("playlist_tracks"):
        out["playlist_tracks"] = [dict(item) for item in request["playlist_tracks"]]
    if request.get("mixer_inputs"):
        out["mixer_inputs"] = [dict(item) for item in request["mixer_inputs"]]
    if request.get("mixer_names"):
        out["mixer_names"] = [dict(item) for item in request["mixer_names"]]
    if request.get("mixer_fx_chains"):
        chains = []
        for position, item in enumerate(request["mixer_fx_chains"]):
            given = Path(item["donor_flp"])
            path = (given if given.is_absolute() else root / given).resolve()
            if not (path.is_relative_to(root) or path == flp_build.BUNDLED_FX_BANK) or path.suffix.lower() != ".flp" or not path.is_file():
                raise ExtraError("DONOR_MISSING", f"mixer_fx_chains[{position}].donor_flp: not an .flp file inside "
                                                  "the workspace")
            entry = {
                "id": f"fxchain{position + 1}",
                "donor_flp": str(path),
                "donor_sha256": item.get("donor_sha256") or flp_build._sha(path.read_bytes()),
                "donor_insert": item["donor_insert"],
                "expected_donor_insert_name": item["expected_donor_insert_name"],
                "target_insert": item["target_insert"],
                "expected_target_insert_name": item["expected_target_insert_name"],
            }
            for flag in ("allow_master", "allow_wrappers", "replace_chain", "copy_eq", "copy_stereo_separation"):
                if flag in item:
                    entry[flag] = item[flag]
            chains.append(entry)
        out["mixer_fx_chains"] = chains
    if request.get("mixer_fx_slots"):
        fx_slots = []
        for position, item in enumerate(request["mixer_fx_slots"]):
            entry = dict(item)
            if item["action"] == "add":
                given = Path(item["donor_flp"])
                path = (given if given.is_absolute() else root / given).resolve()
                if not path.is_relative_to(root) or path.suffix.lower() != ".flp" or not path.is_file():
                    raise ExtraError("DONOR_MISSING", f"mixer_fx_slots[{position}].donor_flp: not an .flp file inside "
                                                      "the workspace")
                entry["donor_flp"] = str(path)
                entry["donor_sha256"] = item.get("donor_sha256") or flp_build._sha(path.read_bytes())
            fx_slots.append(entry)
        out["mixer_fx_slots"] = fx_slots
    if request.get("channel_sampler"):
        out["channel_sampler"] = [{"channel": index_of(item["channel_name"]), "expected_channel_name": item["channel_name"],
                                   "settings": {key: value for key, value in item.items() if key != "channel_name"}}
                                  for item in request["channel_sampler"]]
    if request.get("channel_presets"):
        presets = []
        for position, item in enumerate(request["channel_presets"]):
            path = (root / item["donor_flp"]).resolve()
            if not path.is_relative_to(root) or path.suffix.lower() != ".flp" or not path.is_file():
                raise ExtraError("DONOR_MISSING", f"channel_presets[{position}].donor_flp: not an .flp file inside the workspace")
            presets.append({"channel": index_of(item["channel_name"]), "expected_channel_name": item["channel_name"],
                            "donor_flp": str(path), "donor_channel": item["donor_channel"],
                            "donor_sha256": item.get("donor_sha256") or flp_build._sha(path.read_bytes())})
        out["channel_presets"] = presets
    if request.get("instruments"):
        donors = []
        for position, item in enumerate(request["instruments"]):
            given = Path(item["donor_flp"])
            path = (given if given.is_absolute() else root / given).resolve()
            if not path.is_relative_to(root) or path.suffix.lower() != ".flp" or not path.is_file():
                raise ExtraError("DONOR_MISSING", f"instruments[{position}].donor_flp: not an .flp file inside the "
                                                  "workspace")
            donors.append({"id": f"instrument{position + 1}", "donor_flp": str(path),
                           "donor_sha256": item.get("donor_sha256") or flp_build._sha(path.read_bytes()),
                           "donor_channel": item["donor_channel"], "name": item["name"],
                           "expected_donor_channel_name": item["expected_donor_channel_name"],
                           **({"mixer_insert": item["mixer_insert"]} if "mixer_insert" in item else {})})
        out["donor_channels"] = donors
    if request.get("layer_create"):
        layers = []
        for position, item in enumerate(request["layer_create"]):
            given = Path(item["donor_flp"])
            path = (given if given.is_absolute() else root / given).resolve()
            if not path.is_relative_to(root) or path.suffix.lower() != ".flp" or not path.is_file():
                raise ExtraError("DONOR_MISSING", f"layer_create[{position}].donor_flp: not an .flp file inside the workspace")
            entry = {
                **item,
                "donor_flp": str(path),
                "donor_sha256": item.get("donor_sha256") or flp_build._sha(path.read_bytes()),
            }
            if "children" in item:
                entry["children"] = list(item["children"])
            if "expected_child_names" in item:
                entry["expected_child_names"] = list(item["expected_child_names"])
            layers.append(entry)
        out["layer_create"] = layers
    if request.get("layer_children"):
        out["layer_children"] = [
            {
                **item,
                "children": list(item["children"]),
                **({"expected_children": list(item["expected_children"])} if "expected_children" in item else {}),
                **({"expected_child_names": list(item["expected_child_names"])} if "expected_child_names" in item else {}),
            }
            for item in request["layer_children"]
        ]
    if request.get("new_automation_clips"):
        new_clips = []
        for position, item in enumerate(request["new_automation_clips"]):
            given = Path(item["donor_flp"])
            path = (given if given.is_absolute() else root / given).resolve()
            if not path.is_relative_to(root) or path.suffix.lower() != ".flp" or not path.is_file():
                raise ExtraError("DONOR_MISSING", f"new_automation_clips[{position}].donor_flp: not an .flp file inside the workspace")
            entry = {
                **item,
                "donor_flp": str(path),
                "donor_sha256": item.get("donor_sha256") or flp_build._sha(path.read_bytes()),
                "target": dict(item["target"]),
                "points": [dict(p) for p in item["points"]],
            }
            new_clips.append(entry)
        out["new_automation_clips"] = new_clips
    if request.get("audio_clips"):
        out["audio_clips"] = [{**item, "places": [dict(p) for p in item["places"]]} for item in request["audio_clips"]]
    if request.get("automation"):
        out.update(_automation_fields(request, flp))
    if request.get("markers"):
        out["markers"] = [dict(item) for item in request["markers"]]
    return out


def _automation_fields(request: dict, flp: flp_format.Project) -> dict:
    lane = request["automation_lane"]
    track = lane["track"]
    try:
        states = flp.playlist_tracks()
        if track not in states or states[track]["name"] or any(item.track == track - 1 for item in flp.playlist()):
            raise ExtraError("LANE_TRACK_IN_USE", f"automation_lane.track {track} must be an existing playlist track "
                                                  "with no name and no clips")
        events = flp.automation_events()
        used = {row["control_id"] for row in events["recorded"] + events["initial"]}
        entries = []
        for item in request["automation"]:
            insert = item["insert"]
            if flp_format.mixer_automation_control_id(insert, "volume") in used:
                raise ExtraError("AUTOMATION_EXISTS", f"insert {insert} already has volume automation data in the "
                                                      "project; it is not merged or replaced")
            raw = flp.mixer_volume_raw(insert)
            if raw is None:
                raise ExtraError("UNSUPPORTED_PROJECT", f"insert {insert} has no volume record")
            entries.append({"target": {"mixer_insert": insert, "property": "volume"},
                            "expected_insert_name": item["expected_insert_name"],
                            "initial": raw / flp_format.AUTOMATION_VOLUME_SCALE, "points": item["points"],
                            **({"curve": item["curve"]} if "curve" in item else {})})
    except flp_format.FlpError as exc:
        raise ExtraError("UNSUPPORTED_PROJECT", str(exc)) from exc
    return {"automation": entries, "automation_lane": dict(lane)}


def baseline(saved: flp_format.Project, request: dict, lane_pattern: int | None, root: Path) -> flp_format.Project:
    """``saved`` with the requested non-note changes and nothing else, derived from the REQUEST (not from the builder's
    report). Raises ``ExtraError`` / ``FlpError`` when they cannot be applied or change more than asked."""
    project = flp_format.Project.parse(saved.serialize())
    info = saved.channel_info()

    def index_of(name: str) -> int:
        found = [index for index, entry in info.items() if entry.get("name") == name]
        if len(found) != 1:
            raise ExtraError("CHANNEL_NOT_FOUND", f"channel {name!r}: found {len(found)} times")
        return found[0]

    fields = plan_fields(request, saved, index_of, root)
    expected: dict[str, dict[int, object]] = {"channel_levels": {}, "channel_samples": {}, "mixer_levels": {}}
    try:   # first, like the builder: a track switched on here may take clips of this request
        flp_build._apply_playlist_tracks(project, {"schema_version": "1.3", "playlist_tracks": fields.get("playlist_tracks", [])})
    except flp_build.PlanError as exc:
        raise ExtraError(exc.code, exc.message) from exc
    for item in fields.get("clear_patterns", []):
        try:
            project.clear_pattern(
                item["pattern"],
                expected_name=item["expected_name"],
                expected_note_count=item["expected_note_count"],
                channel=item.get("channel"),
                expected_channel_name=item.get("expected_channel_name"),
                remove_automation=bool(item.get("remove_automation", False)),
            )
        except flp_format.FlpError as exc:
            msg = str(exc)
            if msg.startswith("stale expectation"):
                code = "STALE_EXPECTATION"
            elif msg.startswith("channel ") and " is named " in msg:
                code = "CHANNEL_IDENTITY_MISMATCH"
            elif msg.startswith("pattern ") and " is named " in msg:
                code = "PATTERN_IDENTITY_MISMATCH"
            else:
                code = "CLEAR_PATTERN_REFUSED"
            raise ExtraError(code, msg) from exc
    for item in fields.get("delete_patterns", []):
        try:
            project.delete_pattern(
                item["pattern"],
                expected_name=item["expected_name"],
                remove_clips=bool(item.get("remove_clips", False)),
                remove_automation=bool(item.get("remove_automation", False)),
            )
        except flp_format.FlpError as exc:
            code = "PATTERN_IDENTITY_MISMATCH" if " is named " in str(exc) else "DELETE_PATTERN_REFUSED"
            raise ExtraError(code, str(exc)) from exc
    if fields.get("delete_channels"):
        try:
            project.delete_channels(fields["delete_channels"])
        except flp_format.FlpError as exc:
            code = "CHANNEL_IDENTITY_MISMATCH" if " is named " in str(exc) else "DELETE_CHANNEL_REFUSED"
            raise ExtraError(code, str(exc)) from exc
    for item in fields.get("automation_clips", []):
        try:
            project.set_automation_clip_points(item["channel"], item["points"], expected_name=item["expected_name"])
        except flp_format.FlpError as exc:
            code = "CHANNEL_IDENTITY_MISMATCH" if " is named " in str(exc) else "AUTOMATION_CLIP_REFUSED"
            raise ExtraError(code, str(exc)) from exc
    for item in fields.get("donor_channels", []):
        path = Path(item["donor_flp"])
        data = path.read_bytes()
        if flp_build._sha(data) != item["donor_sha256"]:
            raise ExtraError("DONOR_HASH_MISMATCH", "the donor FLP changed")
        donor = flp_format.Project.parse(data)
        number = item["donor_channel"]
        sample = (flp_build._donor_sample_text(donor, number, path.parent, root)
                  if donor.channel_info()[number]["type"] == 0 else None)
        project.clone_channel_from(donor, number, name=item["name"], mixer_insert=item.get("mixer_insert", 0),
                                   sample_path=sample)
    if fields.get("layer_create"):
        try:
            flp_build._apply_layer_create(
                project,
                project.channel_info(),
                {"schema_version": "1.3", "layer_create": fields["layer_create"]},
                root,
                root,
            )
        except flp_build.PlanError as exc:
            raise ExtraError(exc.code, exc.message) from exc
    if fields.get("layer_children"):
        try:
            flp_build._apply_layer_children(
                project,
                {"schema_version": "1.3", "layer_children": fields["layer_children"]},
            )
        except flp_build.PlanError as exc:
            raise ExtraError(exc.code, exc.message) from exc
    for item in fields.get("channel_samples", []):
        try:
            _file, text = resolve_sample(item["sample"], root)
        except SampleError as exc:
            raise ExtraError(exc.code, exc.message) from exc
        if project.channel_sample_path(item["channel"]) != text:
            expected["channel_samples"][item["channel"]] = text
        project.set_channel_sample_path(item["channel"], text)
    if fields.get("channel_sampler"):
        try:
            flp_build._apply_channel_sampler(project, project.channel_info(),
                                             {"schema_version": "1.3", "channel_sampler": fields["channel_sampler"]})
        except flp_build.PlanError as exc:
            raise ExtraError(exc.code, exc.message) from exc
    if fields.get("channel_presets"):
        try:
            flp_build._apply_channel_presets(project, project.channel_info(),
                                             {"schema_version": "1.3", "channel_presets": fields["channel_presets"]}, root, root)
        except flp_build.PlanError as exc:
            raise ExtraError(exc.code, exc.message) from exc
    for item in fields.get("channel_levels", []):
        before = project.channel_volume_raw(item["channel"])
        after = round(before * item["level"])
        if after != before:
            expected["channel_levels"][item["channel"]] = after
        project.set_channel_volume_raw(item["channel"], after)
    for item in fields.get("channel_params", []):
        ch = item["channel"]
        meta = info.get(ch)
        if meta is None or meta.get("name", "") != item["expected_channel_name"]:
            raise ExtraError(
                "CHANNEL_IDENTITY_MISMATCH",
                f"channel {ch} name mismatch",
            )
        try:
            project.set_channel_params_raw(
                ch,
                filter_cutoff_raw=item.get("filter_cutoff_raw"),
                filter_resonance_raw=item.get("filter_resonance_raw"),
                expected_before=item["expected_before"],
            )
        except flp_format.FlpError as exc:
            code = "STALE_EXPECTATION" if str(exc).startswith("stale expectation") else "CHANNEL_PARAM_REFUSED"
            raise ExtraError(code, str(exc)) from exc
    for item in fields.get("channel_envelopes", []):
        ch = item["channel"]
        meta = info.get(ch)
        if meta is None or meta.get("name", "") != item["expected_channel_name"]:
            raise ExtraError("CHANNEL_IDENTITY_MISMATCH", f"channel {ch} name mismatch")
        env_name = item.get("envelope", "volume")
        kwargs = {k: item[k] for k in flp_format.CHANNEL_ENVELOPE_FIELDS if k in item}
        try:
            project.set_channel_envelope_raw(
                ch,
                envelope=env_name,
                expected_before=item["expected_before"],
                **kwargs,
            )
        except flp_format.FlpError as exc:
            code = "STALE_EXPECTATION" if str(exc).startswith("stale expectation") else "CHANNEL_ENVELOPE_REFUSED"
            raise ExtraError(code, str(exc)) from exc
    for item in fields.get("mixer_levels", []):
        before = project.mixer_volume_raw(item["insert"])
        after = round(before * item["level"])
        if after != before:
            expected["mixer_levels"][item["insert"]] = after
        project.set_mixer_volume_raw(item["insert"], after)
    for item in fields.get("mixer_fx_chains", []):
        path = Path(item["donor_flp"])
        data = path.read_bytes()
        if flp_build._sha(data) != item["donor_sha256"]:
            raise ExtraError("DONOR_HASH_MISMATCH", "the donor FLP changed")
        donor = flp_format.Project.parse(data)
        d_ins, t_ins = item["donor_insert"], item["target_insert"]
        d_name = donor.mixer_insert_name(d_ins)
        if d_name is None or not flp_format.mixer_insert_name_matches(d_ins, d_name, item["expected_donor_insert_name"]):
            raise ExtraError("INSERT_IDENTITY_MISMATCH", f"donor insert {d_ins} name mismatch")
        t_name = project.mixer_insert_name(t_ins)
        if t_name is None or not flp_format.mixer_insert_name_matches(t_ins, t_name, item["expected_target_insert_name"]):
            raise ExtraError("INSERT_IDENTITY_MISMATCH", f"target insert {t_ins} name mismatch")
        try:
            project.clone_mixer_fx_chain(
                donor, d_ins, t_ins,
                allow_master=bool(item.get("allow_master", False)),
                replace_chain=bool(item.get("replace_chain", False)),
                copy_eq=bool(item.get("copy_eq", False)),
                copy_stereo_separation=bool(item.get("copy_stereo_separation", False)),
                allow_wrappers=bool(item.get("allow_wrappers", False)),
            )
        except flp_format.FlpError as exc:
            raise ExtraError("MIXER_FX_CHAIN_REFUSED", str(exc)) from exc
    if fields.get("mixer_fx_slots"):
        try:
            flp_build._apply_mixer_fx_slots(project, {"schema_version": "1.3", "mixer_fx_slots": fields["mixer_fx_slots"]}, root, root)
        except flp_build.PlanError as exc:
            raise ExtraError(exc.code, exc.message) from exc
    for item in fields.get("mixer_slots", []):
        ins, slot = item["insert"], item["slot"]
        name = project.mixer_insert_name(ins)
        if name is None or not flp_format.mixer_insert_name_matches(ins, name, item["expected_insert_name"]):
            raise ExtraError("INSERT_IDENTITY_MISMATCH", f"insert {ins} name mismatch")
        try:
            snap = project.mixer_info(include_empty=True)
            row = next((r for r in snap["inserts"] if r["insert"] == ins), None)
            got_slot = next((s for s in (row or {}).get("slots", []) if s["slot"] == slot), None)
            if got_slot is None or got_slot["plugin"] != item["expected_plugin"]:
                raise ExtraError("SLOT_IDENTITY_MISMATCH", f"insert {ins} slot {slot} plug-in mismatch")
            project.set_mixer_slot_mix_raw(
                ins, slot, item["mix_raw"], allow_master=bool(item.get("allow_master", False))
            )
        except flp_format.FlpError as exc:
            raise ExtraError("MIXER_SLOT_REFUSED", str(exc)) from exc
    for item in fields.get("mixer_params", []):
        ins = item["insert"]
        name = project.mixer_insert_name(ins)
        if name is None or not flp_format.mixer_insert_name_matches(ins, name, item["expected_insert_name"]):
            raise ExtraError("INSERT_IDENTITY_MISMATCH", f"insert {ins} name mismatch")
        try:
            res = project.set_mixer_params_raw(
                ins,
                volume_raw=item.get("volume_raw"),
                pan_raw=item.get("pan_raw"),
                stereo_separation_raw=item.get("stereo_separation_raw"),
                polarity=item.get("polarity"),
                swap_channels=item.get("swap_channels"),
                slots_enabled=item.get("slots_enabled"),
                eq=item.get("eq"),
                expected_before=item["expected_before"],
                allow_master=bool(item.get("allow_master", False)),
            )
            if "volume_raw" in item and res["before"]["volume_raw"] != res["after"]["volume_raw"]:
                expected["mixer_levels"][ins] = res["after"]["volume_raw"]
        except flp_format.FlpError as exc:
            code = "STALE_EXPECTATION" if str(exc).startswith("stale expectation") else "MIXER_PARAM_REFUSED"
            raise ExtraError(code, str(exc)) from exc
    for item in fields.get("mixer_sends", []):
        ins, dst = item["insert"], item["to_insert"]
        src_name = project.mixer_insert_name(ins)
        if src_name is None or not flp_format.mixer_insert_name_matches(ins, src_name, item["expected_insert_name"]):
            raise ExtraError("INSERT_IDENTITY_MISMATCH", f"insert {ins} name mismatch")
        dst_name = project.mixer_insert_name(dst)
        if dst_name is None or not flp_format.mixer_insert_name_matches(dst, dst_name, item["expected_to_insert_name"]):
            raise ExtraError("INSERT_IDENTITY_MISMATCH", f"target insert {dst} name mismatch")
        try:
            project.set_mixer_send_raw(
                ins,
                dst,
                enabled=item["enabled"],
                level_raw=item.get("level_raw"),
                expected_before=item["expected_before"],
            )
        except flp_format.FlpError as exc:
            code = "STALE_EXPECTATION" if str(exc).startswith("stale expectation") else "MIXER_SEND_REFUSED"
            raise ExtraError(code, str(exc)) from exc
    # the existing channels and inserts differ in exactly the requested values
    changes = level_differences(saved, project)
    checks = (("mixer_levels", "insert"),) if fields.get("delete_channels") else (
        ("channel_levels", "channel"), ("channel_samples", "channel"), ("mixer_levels", "insert")
    )
    for check, noun in checks:
        got = {row[noun]: row["after"] for row in changes[check] if not (noun == "channel" and row[noun] not in info)}
        if got != expected[check]:
            raise ExtraError("BASELINE_MISMATCH", f"{check}: the file would change other values than requested")
    if fields.get("new_automation_clips"):
        meter_num, meter_den = flp_build._project_meter(project)
        ticks_per_bar = project.ppq * meter_num * 4 // meter_den
        try:
            flp_build._apply_new_automation_clips(
                project,
                project.channel_info(),
                {"schema_version": "1.3", "new_automation_clips": fields["new_automation_clips"]},
                root,
                root,
                ticks_per_bar,
            )
        except flp_build.PlanError as exc:
            raise ExtraError(exc.code, exc.message) from exc
    if fields.get("audio_clips"):
        meter_num, meter_den = flp_build._project_meter(project)
        try:
            flp_build._apply_audio_clips(project, {"schema_version": "1.3", "audio_clips": fields["audio_clips"]}, root,
                                         project.ppq * meter_num * 4 // meter_den, meter_num * 4 / meter_den * 60.0 / project.tempo,
                                         saved.channels if request.get("replace_playlist") else 0)
        except flp_build.PlanError as exc:
            raise ExtraError(exc.code, exc.message) from exc
    if fields.get("automation"):
        _baseline_automation(project, fields, lane_pattern)
    if fields.get("markers"):
        meter_num, meter_den = flp_build._project_meter(project)
        ticks_per_bar = project.ppq * meter_num * 4 // meter_den
        try:
            flp_build._apply_markers(project, {"schema_version": "1.3", "markers": fields["markers"]}, ticks_per_bar)
        except flp_build.PlanError as exc:
            raise ExtraError(exc.code, exc.message) from exc
    if fields.get("channel_groups"):
        try:
            flp_build._apply_channel_groups(project, {"schema_version": "1.3", "channel_groups": fields["channel_groups"]})
        except flp_build.PlanError as exc:
            raise ExtraError(exc.code, exc.message) from exc
    try:
        flp_build._apply_mixer_inputs(project, {"schema_version": "1.3", "mixer_inputs": fields.get("mixer_inputs", [])})
    except flp_build.PlanError as exc:
        raise ExtraError(exc.code, exc.message) from exc
    for item in fields.get("mixer_names", []):   # last, like the builder: all other checks use the old names
        try:
            project.set_mixer_insert_name(item["insert"], item["new_name"], expected_name=item["expected_insert_name"])
        except flp_format.FlpError as exc:
            raise ExtraError("INSERT_IDENTITY_MISMATCH" if " is named " in str(exc) else "INVALID_ARGUMENT", str(exc)) from exc
    return project


def channel_group_problems(
    edited: flp_format.Project,
    saved: flp_format.Project,
    request: dict,
) -> list[str]:
    """Independently check edited channel groups (231, 146, 145) against the request on ``edited`` itself."""
    entries = request.get("channel_groups") or []
    if not entries:
        return []
    out: list[str] = []
    before = saved.channel_groups()
    if not before.get("supported"):
        return [f"channel_groups unsupported on saved project: {before.get('reason')}"]
    names = [g["name"] for g in before["groups"]]
    active = before["active_group"]
    info = saved.channel_info()
    ch_groups = {ch: saved.channel_group_index(ch) for ch in sorted(info)}
    # New channels (instruments, automation clips) exist only in the edited file; the baseline comparison proves their bytes.
    for ch, meta in edited.channel_info().items():
        if ch not in info:
            info[ch] = meta
            ch_groups[ch] = edited.channel_group_index(ch)
    assigned: set[int] = set()
    for pos, item in enumerate(entries):
        where = f"channel_groups[{pos}]"
        action = item.get("action")
        if action == "add":
            if any(n.casefold() == item["name"].casefold() for n in names):
                out.append(f"{where}: duplicate group name {item['name']!r}")
                return out
            names.append(item["name"])
        elif action == "rename":
            grp = item["group"]
            if not 0 <= grp < len(names) or names[grp] != item["expected_group_name"]:
                out.append(f"{where}: expected group {grp} named {item['expected_group_name']!r}")
                return out
            names[grp] = item["new_name"]
        elif action == "assign":
            ch, grp = item["channel"], item["group"]
            if ch not in info or info[ch].get("name", "") != item["expected_channel_name"]:
                out.append(f"{where}: channel {ch} identity mismatch")
                return out
            if not 0 <= grp < len(names) or names[grp] != item["expected_group_name"]:
                out.append(f"{where}: group {grp} identity mismatch")
                return out
            ch_groups[ch] = grp
            assigned.add(ch)
        else:
            out.append(f"{where}: unsupported action {action!r}")
            return out
    # FL keeps the groups in alphabetical order and the numbers follow it.
    order = sorted(range(len(names)), key=lambda i: names[i].casefold())
    place = {old: new for new, old in enumerate(order)}
    names = [names[i] for i in order]
    active = place.get(active, active)
    ch_groups = {ch: place.get(g, g) if ch in saved.channel_info() or ch in assigned else g for ch, g in ch_groups.items()}
    counts = [0] * len(names)
    for g_idx in ch_groups.values():
        if g_idx is None or not 0 <= g_idx < len(names):
            out.append("invalid simulated channel group index")
            return out
        counts[g_idx] += 1
    expected_summary = {
        "supported": True,
        "groups": [{"index": i, "name": n, "channels": counts[i]} for i, n in enumerate(names)],
        "active_group": active,
        "active_group_name": ("All" if active == -1 else (names[active] if active is not None else None)),
    }
    got = edited.channel_groups()
    if got != expected_summary:
        out.append(f"channel groups differ from the request: expected {expected_summary!r}, got {got!r}")
    for ch, want_grp in ch_groups.items():
        if edited.channel_group_index(ch) != want_grp:
            out.append(f"channel {ch} group index differs from the request: expected {want_grp}, got {edited.channel_group_index(ch)}")
    return out


def marker_problems(
    edited: flp_format.Project,
    saved: flp_format.Project,
    request: dict,
) -> list[str]:
    """Independently check edited arrangement markers and byte-identity of read-only marker types."""
    entries = request.get("markers") or []
    if not entries:
        return []
    out: list[str] = []
    meter_num, meter_den = flp_build._project_meter(saved)
    bar_ticks = saved.ppq * meter_num * 4 // meter_den
    new_meters: dict[int, tuple[int, int]] = {}
    simulated: list[tuple[int, object, str]] = [(m["ticks"], m["type"], m["name"]) for m in saved.markers()]
    try:
        for pos, item in enumerate(entries):
            where = f"markers[{pos}]"
            action = item["action"]
            ticks = flp_build.resolve_marker_ticks(item, "bar", "ticks", bar_ticks, where)
            if action in ("add", "add_time_signature"):
                if any(t == ticks for t, _, _ in simulated):
                    out.append(f"{where}: collision at tick {ticks}")
                    return out
                insert_at = next((i for i, (t, _, _) in enumerate(simulated) if t > ticks), len(simulated))
                meter = f"{item['numerator']}/{item['denominator']}" if action == "add_time_signature" else None
                simulated.insert(insert_at, (ticks, "time_signature" if meter else "normal", meter or item["name"]))
                if meter:
                    new_meters[ticks] = (item["numerator"], item["denominator"])
            else:
                matches = [i for i, (t, _, _) in enumerate(simulated) if t == ticks]
                if len(matches) != 1:
                    out.append(f"{where}: expected one marker at tick {ticks}, found {len(matches)}")
                    return out
                idx = matches[0]
                old_t, old_type, old_name = simulated[idx]
                if old_type != "normal":
                    out.append(f"{where}: read-only marker type {old_type!r} cannot be edited")
                    return out
                if old_name != item["expected_name"]:
                    out.append(f"{where}: expected marker {item['expected_name']!r}, got {old_name!r}")
                    return out
                if action == "rename":
                    simulated[idx] = (old_t, old_type, item["new_name"])
                elif action == "move":
                    new_ticks = flp_build.resolve_marker_ticks(item, "new_bar", "new_ticks", bar_ticks, where)
                    simulated.pop(idx)
                    if any(t == new_ticks for t, _, _ in simulated):
                        out.append(f"{where}: collision at tick {new_ticks}")
                        return out
                    insert_at = next((i for i, (t, _, _) in enumerate(simulated) if t > new_ticks), len(simulated))
                    simulated.insert(insert_at, (new_ticks, old_type, old_name))
                elif action == "delete":
                    simulated.pop(idx)
    except flp_build.PlanError as exc:
        out.append(f"marker verification failed: {exc.message}")
        return out
    got = [(m["ticks"], m["type"], m["name"]) for m in edited.markers()]
    if got != simulated:
        out.append(f"arrangement markers differ from the request: expected {simulated!r}, got {got!r}")
    try:
        kept = edited.read_only_marker_bytes()
        for ticks, code, events in kept:
            if ticks in new_meters and (code, [row for row in events if row[0] in (33, 34)]) != (8, [(33 + k, bytes([n])) for k, n in enumerate(new_meters[ticks])]):
                out.append(f"the time signature at tick {ticks} is not the requested one")
        if [row for row in kept if row[0] not in new_meters] != saved.read_only_marker_bytes():
            out.append("read-only arrangement markers changed bytes")
    except flp_format.FlpError as exc:
        out.append(f"cannot verify read-only arrangement markers: {exc}")
    return out


def layer_problems(
    edited: flp_format.Project,
    saved: flp_format.Project,
    request: dict,
) -> list[str]:
    """Independently check created Layer channels and edited Layer children on ``edited`` itself."""
    creates = request.get("layer_create") or []
    edits = request.get("layer_children") or []
    if not creates and not edits:
        return []
    out: list[str] = []
    try:
        edited._assert_no_stray_layer_events()
    except flp_format.FlpError as exc:
        out.append(f"stray Layer event in edited file: {exc}")
        return out
    saved_info = saved.channel_info()
    edited_info = edited.channel_info()
    layer_kids: dict[int, list[int]] = {
        ch: saved.layer_children(ch)
        for ch, meta in saved_info.items()
        if meta.get("type") == flp_format.LAYER_CHANNEL_TYPE
    }
    # Follow the group by its number in the request (names can be reused by renames), then compare the final name.
    group_names = [g["name"] for g in (saved.channel_groups().get("groups") or [])]
    assigned_after: dict[int, int] = {}
    for change in request.get("channel_groups") or []:
        if change.get("action") == "add":
            group_names.append(change["name"])
        elif change.get("action") == "rename" and 0 <= change["group"] < len(group_names):
            group_names[change["group"]] = change["new_name"]
        elif change.get("action") == "assign":
            assigned_after[change["channel"]] = change["group"]
    base_ch = saved.channels + len(request.get("instruments") or [])
    for pos, item in enumerate(creates):
        ch = base_ch + pos
        meta = edited_info.get(ch)
        if meta is None or meta.get("type") != flp_format.LAYER_CHANNEL_TYPE or meta.get("name") != item["name"]:
            out.append(f"layer_create[{pos}]: channel {ch} metadata differs from request")
            continue
        if "group" in item:
            want_group = assigned_after.get(ch, item["group"])
            want_name = group_names[want_group] if 0 <= want_group < len(group_names) else None
            listed = edited.channel_groups().get("groups") or []
            place = edited.channel_group_index(ch)
            if place is None or not 0 <= place < len(listed) or listed[place]["name"] != want_name:
                out.append(f"layer_create[{pos}]: channel {ch} group index differs from request")
        layer_kids[ch] = list(item.get("children", []))
    for pos, item in enumerate(edits):
        ch = item["channel"]
        if ch not in layer_kids:
            out.append(f"layer_children[{pos}]: channel {ch} is not a Layer channel")
            return out
        before = layer_kids[ch]
        action = item["action"]
        if action == "add":
            layer_kids[ch] = before + list(item["children"])
        elif action == "remove":
            drop = set(item["children"])
            layer_kids[ch] = [x for x in before if x not in drop]
        elif action == "set":
            layer_kids[ch] = list(item["children"])
        else:
            out.append(f"layer_children[{pos}]: unsupported action {action!r}")
            return out
    for ch, want in layer_kids.items():
        if ch not in edited_info or edited_info[ch].get("type") != flp_format.LAYER_CHANNEL_TYPE:
            out.append(f"Layer channel {ch} missing or wrong type in edited file")
            continue
        got = edited.layer_children(ch)
        if got != want:
            out.append(f"Layer channel {ch} children differ from request: expected {want}, got {got}")
    return out


def new_automation_clip_problems(
    edited: flp_format.Project,
    saved: flp_format.Project,
    request: dict,
) -> list[str]:
    """Independently check newly created automation clips against the request on ``edited`` itself."""
    entries = request.get("new_automation_clips") or []
    if not entries:
        return []
    out: list[str] = []
    meter_num, meter_den = flp_build._project_meter(saved)
    bar_ticks = saved.ppq * meter_num * 4 // meter_den
    base_ch = saved.channels + len(request.get("instruments") or []) + len(request.get("layer_create") or [])
    info = edited.channel_info()
    links, unrec = edited.automation_links()
    if unrec:
        out.append("unrecognized automation link(s) in edited file: " + "; ".join(unrec))
    items = edited.playlist()
    for pos, item in enumerate(entries):
        ch = base_ch + pos
        meta = info.get(ch)
        if meta is None or meta.get("type") != flp_format.AUTOMATION_CLIP_CHANNEL_TYPE or meta.get("name") != item["name"]:
            out.append(f"new automation clip channel {ch} metadata differs from request")
            continue
        try:
            got_pts = edited.automation_clip_points(ch)
        except flp_format.FlpError as exc:
            out.append(f"new automation clip channel {ch}: {exc}")
            continue
        want_pts = [(p["beat"], p["value"], p.get("tension", 0.0), p.get("shape", "curve")) for p in item["points"]]
        same_pts = len(want_pts) == len(got_pts) and all(
            abs(b - g["beat"]) < 1e-6 and abs(v - g["value"]) < 1e-6 and abs(t - g["tension"]) < 1e-6 and s == g["shape"]
            for (b, v, t, s), g in zip(want_pts, got_pts)
        )
        if not same_pts:
            out.append(f"new automation clip channel {ch} points differ from request")
        try:
            want_cid = flp_build.resolve_new_automation_target(edited, item["target"], f"new_automation_clips[{pos}].target")
        except flp_build.PlanError as exc:
            out.append(f"new automation clip channel {ch} target invalid: {exc.message}")
            continue
        matched_links = [lk for lk in links if lk["flags"] == 0 and lk["channel"] == ch and lk["control_id"] == want_cid]
        if len(matched_links) != 1:
            out.append(f"new automation clip channel {ch} event 227 link differs from request")
        pos_ticks = int(round((item["bar_start"] - 1) * bar_ticks))
        len_ticks = int(round(item["bars"] * bar_ticks))
        want_end_beats = float(len_ticks) / float(saved.ppq)
        matched_clips = [
            it for it in items
            if it.pattern is None and it.channel == ch and it.track == item["track"] - 1
            and it.position == pos_ticks and it.length == len_ticks
            and it.start_offset == 0.0 and abs(it.end_offset - want_end_beats) < 1e-4
        ]
        if len(matched_clips) != 1:
            out.append(f"new automation clip channel {ch} playlist item differs from request")
    return out


def audio_clip_problems(edited: flp_format.Project, saved: flp_format.Project, request: dict, root: Path) -> list[str]:
    """New audio clips against the request itself: channel, sample, mixer insert, group and every place."""
    entries = request.get("audio_clips") or []
    if not entries:
        return []
    out: list[str] = []
    base = saved.channels + sum(len(request.get(k) or []) for k in ("instruments", "layer_create", "new_automation_clips"))
    info, items = edited.channel_info(), edited.playlist()
    groups = [g["name"].casefold() for g in edited.channel_groups().get("groups") or []]
    moved = {g["channel"] for g in request.get("channel_groups") or [] if g.get("action") == "assign"}
    for pos, item in enumerate(entries):
        ch = base + pos
        meta = info.get(ch, {})
        if (meta.get("type"), meta.get("name"), meta.get("mixer_insert"), meta.get("sample")) != (
                4, item["name"], item.get("mixer_insert", 0), resolve_sample(item["sample"], root)[1]):
            out.append(f"audio clip channel {ch} differs from the request: {meta!r}")
        if groups and ch not in moved and groups[edited.channel_group_index(ch)] != ("audio" if "audio" in groups else "unsorted"):
            out.append(f"audio clip channel {ch} is in the wrong channel group")
        stretch = flp_format.clip_stretch_values(item, flp_build._wav_seconds(str(resolve_sample(item["sample"], root)[0]), []), edited.tempo)
        first, last = edited._channel_span(ch)
        held = [struct.unpack_from("<fiii", value, 96) for eid, value in edited.events[first:last] if eid == 215 and len(value) == 168]
        want = (0.0, 0, 0, 0) if stretch is None else (stretch["units"], stretch["cents"], 0, stretch["mode"])
        if len(held) != 1 or abs(held[0][0] - want[0]) > 0.01 + want[0] * 1e-6 or held[0][1:] != want[1:]:
            out.append(f"audio clip channel {ch} does not have the requested stretching")
    return out


def automation_clip_problems(edited: flp_format.Project, request: dict) -> list[str]:
    """The requested automation points against the edited file itself, not through the writer that made them."""
    out = []
    for item in request.get("automation_clips") or []:
        try:
            got = edited.automation_clip_points(item["channel"])
        except flp_format.FlpError as exc:
            out.append(f"automation clip of channel {item['channel']}: {exc}")
            continue
        want = [(p["beat"], p["value"], p.get("tension", 0.0), p.get("shape", "curve")) for p in item["points"]]
        same = len(want) == len(got) and all(
            abs(b - g["beat"]) < 1e-6 and abs(v - g["value"]) < 1e-6 and abs(t - g["tension"]) < 1e-6 and s == g["shape"]
            for (b, v, t, s), g in zip(want, got))
        if not same:
            out.append(f"automation clip of channel {item['channel']} differs from the request")
    return out


def _baseline_automation(project: flp_format.Project, fields: dict, lane_pattern: int | None) -> None:
    if lane_pattern is None or lane_pattern in project.patterns():
        raise ExtraError("BASELINE_MISMATCH", "the automation lane must be a new pattern")
    meter_num, meter_den = flp_build._project_meter(project)
    bar_ticks = project.ppq * meter_num * 4 // meter_den
    lane = fields["automation_lane"]
    project.add_empty_pattern(lane_pattern)
    project.set_pattern_length(lane_pattern, lane["bars"] * bar_ticks, name=lane.get("name", "Automation"))
    project.set_playlist_track(lane["track"], name=lane.get("name", "Automation"))
    for entry in fields["automation"]:
        points = [(flp_build._automation_ticks(point["bar"], bar_ticks, "points"),
                   flp_format.mixer_volume_automation_raw(point["value"])) for point in entry["points"]]
        events = flp_build.expand_automation(points, entry.get("curve", "step"), project.ppq // 4)
        insert = entry["target"]["mixer_insert"]
        project.add_automation_events(flp_format.mixer_automation_control_id(insert, "volume"),
                                      flp_format.mixer_volume_automation_raw(entry["initial"]), events,
                                      pattern=lane_pattern)


def lane_clip_problem(edited: flp_format.Project, lane: dict) -> str | None:
    """The automation lane has exactly one clip, at bar 1, on its own track."""
    clips = [(item.position, item.length, item.track) for item in edited.playlist() if item.pattern == lane["pattern"]]
    if clips != [(0, lane["length_ticks"], lane["track"] - 1)]:
        return "the automation lane does not have exactly its one clip"
    return None
