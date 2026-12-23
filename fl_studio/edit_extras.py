"""What ``fl_edit_project`` can change besides notes and clips: channel and mixer levels, sampler samples, instruments
cloned from a donor FLP and mixer volume automation (docs/EDIT-LOOP.md).

The builder does the edit. The difference check does not trust its report: ``baseline`` applies the requested changes
(and only them) to a second copy of the saved version, and the edited file is then compared with that baseline by the
same rule as a plain note edit, so anything else that differs is refused.
"""
from __future__ import annotations

from pathlib import Path

from .flp import build as flp_build, format as flp_format
from .flp.verify import level_differences
from .sample_paths import SampleError, resolve_sample

# request field -> (required keys, optional keys, maximum entries)
FIELDS = {
    "channel_levels": ({"channel_name", "level"}, set(), 64),
    "channel_samples": ({"channel_name", "sample"}, set(), 64),
    "mixer_levels": ({"insert", "expected_insert_name", "level"}, set(), 64),
    "instruments": ({"name", "donor_flp", "donor_channel", "expected_donor_channel_name"},
                    {"donor_sha256", "mixer_insert"}, 16),
    "automation": ({"insert", "expected_insert_name", "points"}, {"curve"}, 16),
}
EXTRA_REQUEST_FIELDS = set(FIELDS) | {"automation_lane"}


class ExtraError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


def has_extras(request: dict) -> bool:
    return any(request.get(key) for key in FIELDS)


def validate(request: dict) -> None:
    """Shape checks (values are checked by the builder). Raises ``ExtraError``."""
    def bad(message: str) -> None:
        raise ExtraError("INVALID_ARGUMENT", message)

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
            for key in ("channel_name", "sample", "name", "donor_flp", "expected_donor_channel_name", "donor_sha256"):
                if key in item and (not isinstance(item[key], str) or not item[key]):
                    bad(f"{where}.{key}: non-empty text")
            for key in ("insert", "donor_channel", "mixer_insert"):
                if key in item and (type(item[key]) is not int or item[key] < 0):
                    bad(f"{where}.{key}: an integer >= 0")
        key = {"channel_levels": "channel_name", "channel_samples": "channel_name", "mixer_levels": "insert",
               "instruments": "name", "automation": "insert"}[field]
        values = [item[key] for item in entries]
        if len(values) != len(set(values)):
            bad(f"request.{field}: {key} appears twice")
    levelled = {item["insert"] for item in request.get("mixer_levels", [])}
    if levelled & {item["insert"] for item in request.get("automation", [])}:
        bad("request: one mixer insert cannot be levelled and automated in the same edit")
    new_names = {item["name"] for item in request.get("instruments", [])}
    for field in ("channel_levels", "channel_samples"):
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
    if request.get("channel_levels"):
        out["channel_levels"] = [{"channel": index_of(item["channel_name"]),
                                  "expected_channel_name": item["channel_name"], "level": item["level"]}
                                 for item in request["channel_levels"]]
    if request.get("channel_samples"):
        out["channel_samples"] = [{"channel": index_of(item["channel_name"]),
                                   "expected_channel_name": item["channel_name"], "sample": item["sample"]}
                                  for item in request["channel_samples"]]
    if request.get("mixer_levels"):
        out["mixer_levels"] = [dict(item) for item in request["mixer_levels"]]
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
    if request.get("automation"):
        out.update(_automation_fields(request, flp))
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
    for item in fields.get("channel_samples", []):
        try:
            _file, text = resolve_sample(item["sample"], root)
        except SampleError as exc:
            raise ExtraError(exc.code, exc.message) from exc
        if project.channel_sample_path(item["channel"]) != text:
            expected["channel_samples"][item["channel"]] = text
        project.set_channel_sample_path(item["channel"], text)
    for item in fields.get("channel_levels", []):
        before = project.channel_volume_raw(item["channel"])
        after = round(before * item["level"])
        if after != before:
            expected["channel_levels"][item["channel"]] = after
        project.set_channel_volume_raw(item["channel"], after)
    for item in fields.get("mixer_levels", []):
        before = project.mixer_volume_raw(item["insert"])
        after = round(before * item["level"])
        if after != before:
            expected["mixer_levels"][item["insert"]] = after
        project.set_mixer_volume_raw(item["insert"], after)
    # the existing channels and inserts differ in exactly the requested values
    changes = level_differences(saved, project)
    for check, noun in (("channel_levels", "channel"), ("channel_samples", "channel"), ("mixer_levels", "insert")):
        got = {row[noun]: row["after"] for row in changes[check] if not (noun == "channel" and row[noun] not in info)}
        if got != expected[check]:
            raise ExtraError("BASELINE_MISMATCH", f"{check}: the file would change other values than requested")
    if fields.get("automation"):
        _baseline_automation(project, fields, lane_pattern)
    return project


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
