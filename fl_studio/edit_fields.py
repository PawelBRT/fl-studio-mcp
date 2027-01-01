"""What each field of an fl_edit_project request takes. The tool description names the fields; the full text is read on
demand with ``guide(task="edit_fields:<field>")`` and comes back with a refusal of that field."""
from __future__ import annotations

FIELDS: dict[str, str] = {
    "project_flp": (
        "(workspace path of the FLP currently open in FL)"
    ),
    "patterns": (
        "[{id, channel_name (exact live name), notes [{start_beats, length_beats, key, velocity, pan? (-64..64), pitch_cents? "
        "(-1200..1200 in tens), release? (0..128, normal 64), mod_x? and mod_y? (0..255, normal 128), color? (0..15), slide? "
        "(true: an FL slide note, FL's own synths follow it, most VST plug-ins do not), porta? (true: this note glides from the one before; "
        "glide time = channel_sampler slide_time), mute? (true: kept but silent)}] | midi {path, "
        "track?, midi_channel?}, transpose?, replace_pattern?, name? (event 193), channel_only? (keep other channels "
        "byte-for-byte), transform? (steps run on the inline notes, in order: [{do: arpeggiate, step_beats 0.25, pattern "
        "up|down|up_down|down_up|as_played, octaves 1..4, gate 0..1} | {do: strum, spread_beats 0.0625, direction "
        "up|down|alternate} | {do: humanize, timing_beats, velocity_range, length_beats, seed} | {do: quantize, grid_beats 0.25, "
        "strength 0..1, quantize_length?, scale? (major, minor, dorian ...), root? (C, F#)}])}]"
    ),
    "clips": (
        "[{pattern (an id above or an existing number), track, bar_start, bars}]"
    ),
    "clear_patterns": (
        "[{pattern, expected_name, expected_note_count, channel?, expected_channel_name?, remove_automation?}] "
        "(empties notes of a pattern or one channel inside it, keeps number, name and playlist clips)"
    ),
    "delete_patterns": (
        "[{pattern, expected_name, remove_clips?, remove_automation?}] (no renumbering)"
    ),
    "delete_channels": (
        "[{channel, expected_name, remove_notes?, remove_clips?, remove_automation?, remove_from_layer?}] (refuses "
        "deleting a Layer itself, non-Layer event 94, 227 src_id!=0, 238/226 links; renumbers surviving Layer "
        "children and refuses deleting a child unless remove_from_layer=true; post-checks renumbered "
        "channels/Layers/notes/clips)"
    ),
    "channel_groups": (
        "[{action: add|rename|assign, "
        "name|group/expected_group_name/new_name|channel/expected_channel_name/group/expected_group_name}] (events "
        "231/145; appends new groups to keep existing indices; refuses delete, reserved names "
        "All/Unsorted/Audio/Automation, non-UTF-16LE 231, missing 231, and combining with delete_channels)"
    ),
    "layer_create": (
        "[{name, donor_flp, donor_channel, expected_donor_channel_name, donor_sha256?, group?, expected_group_name?, "
        "children?, expected_child_names?}] (clones a type-3 Layer donor, strips all donor event 94 children, assigns"
        " target children/group; refuses non-Layer donor, disabled donor, missing/duplicate/self children, combining "
        "with delete_channels)"
    ),
    "layer_children": (
        "[{action: add|remove|set, channel, expected_name, children, expected_children?, expected_child_names?}] "
        "(edits event 94 children on an existing Layer; refuses non-Layer target, a Layer as a child (FL drops it), "
        "duplicates, missing children, stale expectations, stray event 94, combining with delete_channels)"
    ),
    "channel_levels": (
        "[{channel_name, level (0.1..4 times the current volume)}]"
    ),
    "channel_presets": (
        "[{channel_name, preset}] (another preset of the SAME plug-in on an existing channel; preset = an id from the presets "
        "tool or a workspace .fst path; the sound is not proven by the name, listen to it)"
    ),
    "channel_samples": (
        "[{channel_name, sample}]"
    ),
    "channel_sampler": (
        "[{channel_name, and any of: reverse, normalize, remove_dc, invert_phase, swap_stereo (true/false), start 0..0.999, length "
        "0.001..1 (share of what is left after start), stretch_beats (the sample then lasts this many beats at any tempo; 0 = off), "
        "stretch_ratio 0.25..4 (2 = twice as long), stretch_mode resample|auto|e3_generic|e3_mono (resample changes the pitch with the "
        "length), pitch_semitones -24..24 (not with resample), loop 'off' | 'file' (the loop written in the WAV) | {start, end} (repeat this "
        "part while the note is held; frames of the sample file = seconds x its sample rate; pick points where the wave crosses zero "
        "the same way, or it clicks), loop_ping_pong (true: forth and back)}] for sampler channels; mono, portamento (true/false) and slide_time "
        "(0..1660, FL's own units, default 500: how long slides and porta notes glide) also for plug-in channels. Not supported: "
        "crossfade, declicking"
    ),
    "mixer_levels": (
        "[{insert, expected_insert_name, level}]"
    ),
    "mixer_slots": (
        "[{insert, expected_insert_name, slot, expected_plugin, mix_raw (0..12800), allow_master?}] (no enabled)"
    ),
    "mixer_params": (
        "[{insert, expected_insert_name, expected_before, volume_raw? (0..16000), pan_raw?, stereo_separation_raw?, "
        "polarity?, swap_channels?, slots_enabled? (booleans, event 236 bits 0/1/2), eq? {low|mid|high: {gain_raw? "
        "(-1800..1800), freq_raw? (0..65536), width_raw? (0..65536)}}, allow_master?}]"
    ),
    "channel_params": (
        "[{channel, expected_channel_name, expected_before, filter_cutoff_raw? (0..256), filter_resonance_raw? "
        "(0..256)}] (event 219; refuses automated knobs)"
    ),
    "channel_envelopes": (
        "[{channel, expected_channel_name, expected_before, envelope? (volume|pan|cutoff|resonance|pitch), enabled?, "
        "predelay?, attack?, hold?, decay?, sustain?, release?, amount?, lfo_predelay?, lfo_attack?, lfo_amount?, "
        "lfo_speed?, lfo_shape?, attack_tension?, decay_tension?, release_tension?}] (sampler event 218; time raw "
        "100..65536 = about 0.064*1000**(raw/65536)-0.0587 s, sustain 0..128, amount/lfo_amount -128..128, lfo_shape "
        "0..2, tension -101..100; pan: only the lfo_ fields; cutoff, resonance and pitch envelopes need enabled=true;"
        " current values: flp inspect)"
    ),
    "mixer_sends": (
        "[{insert, to_insert, expected_insert_name, expected_to_insert_name, enabled, expected_before, level_raw? "
        "(0..16000)}] (refuses self-send, routing cycles, Master source, automated sends)"
    ),
    "playlist_tracks": (
        "[{track (1-based), expected_name (\"\" when unnamed), new_name?, color? \"#RRGGBB\", icon? (FL's number, 0 none), height? "
        "(0.25..4, 1 = normal), enabled?, grouped? (true = belongs to the group of the track above), mute_locked?}]. Name, color, "
        "mute and lock alone: live with fl_patterns playlist.identity, playlist.state, playlist.mute_lock; height, group and icon "
        "only here"
    ),
    "mixer_inputs": (
        "[{insert (1..125), expected_insert_name, expected_input (-1 = none), record_input (-1 = none, 0 = the first input "
        "of fl_state mixer_inputs)}]. Alone: live with fl_set mixer.track_input, which also arms the insert; the file does not arm it"
    ),
    "mixer_names": (
        "[{insert, expected_insert_name, new_name}] (not the Master; every other entry of the request uses the names "
        "from BEFORE the edit)"
    ),
    "mix_setup": (
        "[{kind, inserts: [{insert, expected_insert_name, level_raw?}], bus?, name?}] (ready-made setups with FL's "
        "own effects. kind drum_bus|vocal_bus|music_bus|bass_bus: a free insert becomes the bus, the inserts go to it"
        " instead of the Master; reverb_send|delay_send: a free insert becomes the return, the inserts keep their "
        "Master route and send level_raw, default 5120; vocal_chain|bass_chain|kick_chain|lead_chain: effects "
        "straight on inserts that have none. Starting settings, not a finished mix: listen and adjust the compressor "
        "threshold)"
    ),
    "mixer_fx_chains": (
        "[{donor_flp, donor_insert, expected_donor_insert_name, target_insert, expected_target_insert_name, "
        "donor_sha256?, allow_master?, replace_chain?, copy_eq?, copy_stereo_separation?, allow_wrappers?}] (wrappers"
        " refused unless allow_wrappers=true with same machine + local binary; no paths returned)"
    ),
    "mixer_fx_slots": (
        "[{action: remove|move|add, ...}] (single FX slot edits; keeps slot count unchanged). "
        "add an effect with a preset: {action: add, preset (an id from the presets tool or a workspace .fst path), target_insert, "
        "expected_target_insert_name, target_slot, replace_slot? with expected_target_plugin, allow_master?}. add from another "
        "project: donor_flp, donor_insert, expected_donor_insert_name, donor_slot, expected_donor_plugin instead of preset"
    ),
    "instruments": (
        "[{name, preset, mixer_insert?}] (a new channel with a synth preset; preset = an id from the presets tool or a workspace "
        ".fst path) or [{name, donor_flp, donor_channel, expected_donor_channel_name, donor_sha256?, mixer_insert?}] (a channel "
        "copied from another project)"
    ),
    "automation": (
        "[{insert, expected_insert_name, points [{bar, value 0..0.8}], curve? step|linear}]"
    ),
    "automation_lane": (
        "{bars, track (empty, unnamed), name?}"
    ),
    "automation_clips": (
        "[{channel, expected_name, points [{beat from 0, value 0..1, tension? -1..1, shape? curve|hold}]}] (all "
        "points of an EXISTING automation clip; it must lie on the playlist to be heard)"
    ),
    "new_automation_clips": (
        "[{name, target, points, track, bar_start, bars, donor_flp + donor_channel + expected_donor_channel_name? (none = a plain clip), "
        "donor_sha256?, allow_master?}] (create a new type-5 clip linked via event 227 to "
        "mixer_volume/pan/slot_mix/fx_param 0..4095, channel_volume/pan/pitch/filter_cutoff/filter_resonance, or "
        "channel_plugin_param 0..4095; a plug-in inside Fruity Wrapper is named by its own name in expected_plugin; "
        "refuses already automated/linked controls, automation-clip targets, occupied track ranges)"
    ),
    "audio_clips": (
        "[{name, sample (WAV path), mixer_insert?, source_bpm?, pitch_semitones? (-24..24), stretch_mode? (auto|e3_generic|"
        "e3_mono|resample), places [{track, bar_start, bars, source_start_s? (seconds in the WAV)}]}] (new audio clip channels "
        "on the playlist, one channel in many places; with source_bpm = the tempo of the recording FL stretches it to the "
        "project tempo and it follows later tempo changes; without all three the sample keeps its own speed; it must be long enough)"
    ),
    "markers": (
        "[{action: add|rename|move|delete, bar|ticks, name|expected_name|new_name, new_bar|new_ticks}] (normal markers) or "
        "[{action: add_time_signature, bar|ticks, numerator 1..16, denominator 2|4|8|16}] (the meter from there on; put it on a bar "
        "line). bar is always counted in the project's own meter, so behind a meter change give ticks. Existing time_signature "
        "and other markers stay read-only and byte-identical"
    ),
    "allow_reload": (
        "(only when the user accepts a load that LIVE_ROUTE_EXISTS or RELOAD_TOO_SOON refused)"
    ),
    "tempo_bpm": (
        "10..522: a new project tempo together with other changes of the file; alone use fl_transport transport.tempo, FL then "
        "does the same without a load. Patterns, automation and clips made with source_bpm follow the tempo; a clip that keeps "
        "its own speed keeps its seconds, so it gets longer or shorter in bars (other_changes.tempo counts them; "
        "overlapping_clips > 0: look at the playlist). Refused when the project automates its tempo"
    ),
    "replace_playlist": (
        "(default false)"
    ),
    "dry_run": (
        "(default TRUE: validates, builds in a temp dir, compares, returns the plan; touches nothing)."
    ),
}
