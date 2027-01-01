"""Read-only comparison of saved FLP semantics, independent of build completion.

This proves only the checked file contents. It never claims that a file is open
in FL, that a bounce came from it, or that a listener approved its sound.
"""
from collections import Counter, defaultdict
from pathlib import Path
import hashlib
import math
import struct
from .format import Project, ITEM_SIZE, FlpError, MIXER_INSERT_MAX

MAX_FLP_BYTES = 128 * 1024 * 1024
CLIP_COUNTER_RANGE = (32, 36)  # Half-open; native counter documented in format.py.


def _clip_record(template):
    if len(template) != ITEM_SIZE:
        raise ValueError('Unsupported playlist record size')
    start, stop = CLIP_COUNTER_RANGE
    return template[:start] + bytes(stop - start) + template[stop:]


def stable_project(path, expected_sha256=None):
    path = Path(path).expanduser()
    if not path.is_absolute() or path.suffix.lower() != '.flp':
        raise ValueError('An absolute .flp path is required')
    before = path.stat()
    if not 0 < before.st_size <= MAX_FLP_BYTES:
        raise ValueError('FLP size is outside the supported limit')
    data = path.read_bytes()
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError('FLP changed while being read; no comparison accepted')
    digest = hashlib.sha256(data).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError('FLP SHA256 precondition failed')
    return Project.parse(data), {'path': str(path.resolve()), 'sha256': digest, 'bytes': len(data)}


def decoded_levels(project):
    """Decoded, human-readable levels and sample paths (``Project.channel_volume_raw``, ``mixer_volume_raw``,
    ``channel_sample_path``). A value that cannot be decoded is the text ``error: ...`` so that a layout change is a
    difference, never a silent skip. Channels/inserts are keyed by their index as text."""
    def guarded(read):
        try:
            return read()
        except FlpError as exc:
            return f'error: {exc}'
    channels = [index for index, _, _ in project._channel_blocks()]
    channel_levels = {str(i): guarded(lambda i=i: project.channel_volume_raw(i)) for i in channels}
    channel_samples = {}
    for i in channels:
        try:
            path = project.channel_sample_path(i)
        except FlpError as exc:
            if 'not a sampler channel' in str(exc):
                continue  # only sampler channels carry a sample path
            path = f'error: {exc}'
        if path is not None:
            channel_samples[str(i)] = path
    mixer_levels = {}
    for insert in range(MIXER_INSERT_MAX + 1):
        raw = guarded(lambda insert=insert: project.mixer_volume_raw(insert))
        if raw is not None:
            mixer_levels[str(insert)] = raw
    return dict(channel_levels=channel_levels, mixer_levels=mixer_levels, channel_samples=channel_samples)


def level_differences(expected, actual):
    """Readable diff of the decoded levels/samples: [{channel|insert, name, before, after}] per check."""
    a, b = decoded_levels(expected), decoded_levels(actual)
    names = {'channel': {str(k): v.get('name') for k, v in {**expected.channel_info(), **actual.channel_info()}.items()}}
    out = {}
    for check, noun in (('channel_levels', 'channel'), ('mixer_levels', 'insert'), ('channel_samples', 'channel')):
        rows = []
        for key in sorted(set(a[check]) | set(b[check]), key=int):
            if a[check].get(key) != b[check].get(key):
                row = {noun: int(key), 'before': a[check].get(key), 'after': b[check].get(key)}
                if noun == 'channel':
                    row['name'] = names['channel'].get(key)
                else:
                    row['name'] = expected.mixer_insert_name(int(key)) or actual.mixer_insert_name(int(key)) or ''
                rows.append(row)
        out[check] = rows
    out['units'] = 'channel_levels: raw 0..12800 (10000 = default); mixer_levels: raw, 12800 = 0 dB; before = expected file, after = actual file'
    return out


def snapshot(project):
    notes = {str(k): sorted(n.encode().hex() for n in v)
             for k, v in project.patterns().items()}
    clips = []
    for item in project.playlist():
        if not math.isfinite(item.start_offset) or not math.isfinite(item.end_offset):
            raise ValueError('Unsupported non-finite clip offset')
        clips.append((item.position, item.length, item.track, item.pattern,
                      item.channel, item.start_offset, item.end_offset,
                      item.template[14:24].hex(), item.template[36:].hex()))
    channel_info = project.channel_info()
    # Preserve generator data, not merely the human-facing preset name.
    plugin_states = {}
    for ch, first, end in project._channel_blocks():
        chunks = [v for eid, v in project.events[first:end] if eid == 213]
        plugin_states[str(ch)] = [hashlib.sha256(v).hexdigest() for v in chunks]
    playlist_metadata = [(eid, value.hex()) for eid, value in project.events if eid in (238, 239)]
    meter = [(eid, value.hex()) for eid, value in project.events if eid in (17, 18)]
    return dict(header=(project.fmt, project.channels), tempo=project.tempo, ppq=project.ppq, meter=meter,
                playlist_metadata=playlist_metadata, channels=channel_info,
                pattern_notes=notes, clips=Counter(clips), plugin_states=plugin_states,
                **decoded_levels(project))


def opaque_snapshot(project, ignore_elapsed_time=False):
    """Hash the ordered event stream outside separately verified payloads.

    This deliberately interprets no undocumented mixer/automation fields. A
    native serializer may change bytes without changing audible music.
    Include note and plugin payloads as well: strict byte preservation must
    retain their stream position/owner, including mixer plugin state. For 233,
    preserve a location marker; item geometry/flags have a separate comparison
    which intentionally ignores the per-item counter.
    """
    digest = hashlib.sha256()
    by_id = {}
    count = 0
    ignored = []
    for eid, value in project.events:
        if eid == 233:
            value = b'playlist_items_compared_separately'
        if eid == 237 and ignore_elapsed_time:
            # Format fact independently checked against our consecutive native
            # FL26.1.7 saves and PyFLP's Timestamp layout: two little-endian
            # float64 fields, creation date followed by accumulated work time.
            if len(value) != 16 or not all(math.isfinite(x) and x >= 0
                                          for x in struct.unpack('<dd',value)):
                raise ValueError('Unsupported timestamp layout; elapsed time not ignored')
            value = value[:8] + bytes(8)
            ignored.append(dict(event_id=237,payload_byte_range=[8,16],meaning='elapsed_project_time'))
        frame = bytes([eid]) + len(value).to_bytes(8, 'little') + value
        digest.update(frame)
        by_id.setdefault(eid, hashlib.sha256()).update(frame)
        count += 1
    return dict(sha256=digest.hexdigest(), event_count=count, volatile_excluded=ignored,
                by_id={str(k): v.hexdigest() for k, v in by_id.items()})


def channel_differences(before, after):
    """Which channels were added, removed or changed, by name: a reader sees at once whose plug-in differs."""
    rows = []
    for index in sorted(set(before['channels']) | set(after['channels'])):
        old, new = before['channels'].get(index), after['channels'].get(index)
        row = dict(channel=index, name=(new or old).get('name'))
        if old is None or new is None:
            rows.append(dict(row, change='added' if old is None else 'removed'))
            continue
        fields = {key: dict(before=old.get(key), after=new.get(key))
                  for key in sorted(set(old) | set(new)) if old.get(key) != new.get(key)}
        state = before['plugin_states'].get(str(index)) != after['plugin_states'].get(str(index))
        if fields or state:
            rows.append(dict(row, change='changed', fields=fields, plugin_state_differs=state))
    return rows


def clip_record_differences(expected, actual):
    """Bounded diagnostics, not permission to ignore native byte rewrites.

    Cancel unchanged records before pairing. Pair only a single remaining record
    on each side at the same decoded geometry; duplicates are explicitly
    ambiguous. Normalizing only the documented counter retains byte offsets.
    """
    def groups(project):
        out = defaultdict(Counter)
        for item in project.playlist():
            anchor = (item.position, item.length, item.track, item.pattern,
                      item.channel, item.start_offset, item.end_offset)
            raw = _clip_record(item.template)
            out[anchor][raw] += 1
        return out
    left, right = groups(expected), groups(actual)
    offsets = Counter()
    examples = []
    paired = ambiguous = unpaired_left = unpaired_right = 0
    for anchor in sorted(left.keys() | right.keys(), key=repr):
        a, b = left.get(anchor, Counter()), right.get(anchor, Counter())
        removed, added = a - b, b - a
        nr, na = sum(removed.values()), sum(added.values())
        if nr == na == 1:
            before, after = next(iter(removed)), next(iter(added))
            changed = [i for i in range(ITEM_SIZE) if before[i] != after[i]]
            offsets.update(changed)
            paired += 1
            if len(examples) < 20:
                examples.append(dict(geometry=list(anchor),
                    byte_changes=[dict(offset=i, before=before[i], after=after[i])
                                  for i in changed]))
        elif nr or na:
            unpaired_left += nr
            unpaired_right += na
            if nr and na:
                ambiguous += 1
    return dict(geometry_equal=Counter({k: sum(v.values()) for k, v in left.items()}) ==
                               Counter({k: sum(v.values()) for k, v in right.items()}),
                unique_record_pairs=paired, ambiguous_geometry_groups=ambiguous,
                unpaired_expected_records=unpaired_left, unpaired_actual_records=unpaired_right,
                byte_change_counts=[dict(offset=i, record_count=offsets[i]) for i in sorted(offsets)],
                byte_change_counts_scope='unique_pairs_only',
                examples=examples, examples_truncated=paired > len(examples),
                excluded_byte_ranges=[list(CLIP_COUNTER_RANGE)], semantic_interpretation=False,
                diagnostic_only=True)


def compare_projects(expected_flp, actual_flp, expected_sha256=None, actual_sha256=None,
                     require_opaque_equal=False, ignore_elapsed_time=False):
    if type(require_opaque_equal) is not bool or type(ignore_elapsed_time) is not bool:
        raise ValueError('Verification policy flags must be booleans')
    expected, expected_file = stable_project(expected_flp, expected_sha256)
    actual, actual_file = stable_project(actual_flp, actual_sha256)
    a, b = snapshot(expected), snapshot(actual)
    checks = {field: a[field] == b[field] for field in a}
    opaque_a, opaque_b = opaque_snapshot(expected,ignore_elapsed_time), opaque_snapshot(actual,ignore_elapsed_time)
    opaque_equal = opaque_a['sha256'] == opaque_b['sha256']
    # Unsupported versions/markers are rejected by the decoder above. Also
    # check original record bytes in EVERY mode for other normalization/opaque changes.
    def raw_clips(project):
        # Same multiset semantics as the existing decoded comparison: record
        # order is not certified as playback-equivalent by this file check.
        return Counter(_clip_record(item.template) for item in project.playlist())
    checks['playlist_record_preservation'] = raw_clips(expected) == raw_clips(actual)
    if require_opaque_equal:
        checks['opaque_event_preservation'] = opaque_equal
    removed = a['clips'] - b['clips']
    added = b['clips'] - a['clips']
    def examples(counter):
        return [dict(clip=list(row), count=count) for row, count in list(counter.items())[:20]]
    return dict(schema_version='1.3', status='matched' if all(checks.values()) else 'mismatch',
                verified=all(checks.values()), verification_basis='stable_saved_flp_semantic_comparison',
                expected_file=expected_file, actual_file=actual_file, checks=checks,
                differences=dict(removed_clips=examples(removed), added_clips=examples(added),
                    removed_clip_count=sum(removed.values()), added_clip_count=sum(added.values()),
                    clip_record_changes=clip_record_differences(expected, actual),
                    level_changes=level_differences(expected, actual),
                    changed_channels=channel_differences(a, b),
                    changed_patterns=sorted(k for k in set(a['pattern_notes']) | set(b['pattern_notes'])
                                            if a['pattern_notes'].get(k) != b['pattern_notes'].get(k))),
                live_project_identity_verified=False, render_provenance_verified=False,
                opaque_preservation=dict(required=require_opaque_equal, equal=opaque_equal,
                    expected_sha256=opaque_a['sha256'], actual_sha256=opaque_b['sha256'],
                    expected_event_count=opaque_a['event_count'], actual_event_count=opaque_b['event_count'],
                    changed_event_ids=sorted((k for k in set(opaque_a['by_id']) | set(opaque_b['by_id'])
                                             if opaque_a['by_id'].get(k) != opaque_b['by_id'].get(k)), key=int),
                    framing='sha256(event_id_u8 + payload_length_u64_little_endian + payload)',
                    volatile_excluded=dict(expected=opaque_a['volatile_excluded'],actual=opaque_b['volatile_excluded']),
                    ignore_elapsed_time=ignore_elapsed_time,
                    playlist_payload_replaced_with_position_marker=True,
                    included_in_verified=require_opaque_equal,
                    semantic_interpretation=False),
                not_compared=['mixer_effects_and_mixer_parameters_other_than_insert_volume', 'automation', 'pattern_names_colors_custom_lengths', 'markers', 'opaque_global_events'],
                musical_acceptance='not_assessed',
                limitations=['Playlist track records and clip flags are compared as opaque bytes; a difference needs diagnosis, not automatic acceptance.',
                             'Opaque event preservation is byte-level only; native reserialization can produce a conservative mismatch. Report-only mode does not block such differences.',
                             'channel_levels (channel volume), mixer_levels (insert volume) and channel_samples (sampler sample path) are decoded and compared in every mode; require_opaque_equal remains the byte-level guard for everything else.',
                             'Plugin-state hash mismatch is conservative: it can be a nondeterministic serialization change, not a proven audible change.',
                             'A matching file does not prove it is loaded in FL or that a render came from it.'])


PROJECT_VERIFY_TOOL = {
    'name': 'project_verify',
    'description': 'Compare saved FLPs: notes, clips, channels/routing, channel and insert volumes, sampler sample paths, generator state. Every mode checks original playlist record bytes except documented counters; bounded byte diagnostics never authorize ignoring changes. Optional require_opaque_equal also blocks any change in remaining ordered events, without claiming semantic mixer/automation decoding. Does not open/save FL or certify a render or musical quality.',
    'annotations': {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True},
    'inputSchema': {'type': 'object', 'additionalProperties': False,
        'required': ['expected_flp', 'actual_flp'],
        'properties': {'expected_flp': {'type': 'string', 'minLength': 1},
                       'actual_flp': {'type': 'string', 'minLength': 1},
                       'expected_sha256': {'type': 'string', 'pattern': '^[a-f0-9]{64}$'},
                       'actual_sha256': {'type': 'string', 'pattern': '^[a-f0-9]{64}$'},
                       'require_opaque_equal': {'type': 'boolean', 'default': False},
                       'ignore_elapsed_time': {'type': 'boolean', 'default': False,
                           'description':'Explicitly ignore only event 237 bytes 8..15 accumulated work time; preserve creation date and reject unknown layout.'}}}}
