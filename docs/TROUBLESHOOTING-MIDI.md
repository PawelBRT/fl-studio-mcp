# No MIDI connection and loopMIDI: diagnostic procedure

> Moved from the knowledge base (chapter 26, incident of 2026-10-25). In the new server the connection state is read by
> `fl_state` with scope `connection`; tool names of the old broker (for example `fl_diagnose_connection`) correspond to
> that scope. The MIDI port is still called `PostFader`; the bridge script is in `fl_studio/bridge/fl_script/`.

Scope: Windows, Universal Bridge and loopMIDI. This is a diagnostic procedure, not a new transport and not proof that
every timeout has the same cause.

## Diagnosis returned by the server

A failed `fl_state` with scope `connection` also returns a `diagnosis` field (see `fl_studio/diagnose.py`): `checks`
(each with `check`, `ok` and `detail`; `ok` is null when a check could not run), `cause` and `next_step`. The checks
are: MIDI enabled, port configured, backend loads, port visible as input and output (only when a port is configured),
FL Studio running, bridge script installed and matching. The first failed check names the cause; if all pass, the cause
is derived from the error code. It only reads: it opens no MIDI port, sends nothing to FL and writes no file. It does
not detect a muted loopMIDI port (see below).

## What was confirmed

On 2026-10-25 FL was running and responding on Windows, Script output ended with `ready: MIDI`, and the PostFader input
and output were active on port 42. The server received no hello. The native console confirmed the correct source
80d8ed92, the assignment `(True, ready)` and a working OnIdle. Only the loopMIDI panel showed `PostFader [muted]`.
After unmuting the port, MCP reads returned immediately. Raising the FL window, Reload script, refreshing devices and
restarting the idle broker had not helped before.

The unmuting was observed after user activity: the automation got a notice of user interaction and read the state
again. Do not attribute that action to Codex. Feedback detection was not disabled and the threshold of 5000 commands
per 5 s was not changed. The reason for the original mute is NOT ESTABLISHED: possibly a manual action or traffic
detection by loopMIDI. The counter of 51387140 bytes alone does not prove a loop or when it happened.

## Order of checks for models

1. Do not repeat an uncertain mutation. Check the task status and only then `fl_state` (scope `connection`). Separate
   a missing hello from a response identity error.
2. Check that the FL process really runs in the right Windows session. A restricted process list may be incomplete. Do
   not conclude "FL is closed" only from a missing entry in one tool; on 2026-10-25 a second read showed PID 43740.
3. `ready: MIDI` confirms that the script initialized, not that a packet reached the host. Handle the active input and
   the associated output and their matching port separately.
4. If the device name exists but the host receives no hello, also check mute in the virtual cable application.
   Standard enumeration of MIDI ports is not enough to read that state. This step currently needs the loopMIDI panel;
   do not claim that MCP recognized the mute automatically.
5. Read the state, the counters and the feedback settings before unmuting. Do not change thresholds or disable the
   protection to hide the problem. Do not create a port with a similar name and do not delete a working port as a
   "repair".
6. After transmission is restored: an explicit handshake, matching source/session, diagnostics
   `response_identity_enforced=true`, no growth of conflicts, two matching reads. A read-only name probe does not run
   fill/reroll and does not confirm their semantics.
7. Check that the port stays unmuted and traffic is limited. Another mute or a sharp rise in traffic means stopping the
   test and analyzing sources and routes, not looping automatic unmute attempts. Do not start periodic polling by
   models.
8. Document the limits of the comparison: if the state before recovery was unavailable, do not declare that the whole
   session is unchanged. Only a reachable baseline allows comparing dirty/undo/counters and transport in later reads.

## Relation to response verification

The installer stamps the script with its source SHA-256. After a consistent ping v1, the host binds replies to the
session/source and addresses further requests. Its own old epochs get an explicit refusal; other parties' addresses are
still ignored. This is not cryptographic authentication, nor protection against an old script executing an unguarded
command. A refusal of one RPC must not be taken as proof that a whole multi-step workflow did nothing.

A manual copy without a stamp remains legacy, of unknown origin. A modern client that has bound earlier does not accept
a downgrade. An extra ban on legacy writes at the broker level is idea P3, currently NOT implemented. The default
installation of 2026-10-25 is stamped, and the native acceptance took place with writes disabled.

Evidence: checked natively (audit findings F40-F42). The vendor's
information about virtual ports and tray operation: https://www.tobias-erichsen.de/software/loopmidi.html . That page
does not prove the cause of the local mute; the thresholds and state come from the panel as actually read.

## 2026-10-25: NeuralNote shares the control port (F42)

The owner named the program "NeutralNote"; the installation is NeuralNote 2.1.0. Reading the saved configuration
NeuralNote.settings confirms PostFader both as defaultMidiOutput and as an enabled MIDIINPUT. The file was modified at
08:03:34 UTC, before the MCP connection was recovered at 08:42 UTC. This proves a shared bus, not a historical loop or
an automatic mute. The owner mentioned possible use of sending MIDI to FL, not certainty about the cause. NeuralNote
was not started, no MIDI was played and no configuration was changed. Do not equate shouldMuteInput with muting the
loopMIDI port. The feedback protection stays enabled.

Recommended separation: PostFader only for MCP; musical material through .mid export/import or a separate, deliberately
configured one-way port. Removing PostFader from NeuralNote's input/output is NOT implemented yet. When doing it,
check the application's state and keep a copy of its settings; do not overwrite its state in memory.
Evidence: the routing configuration was inspected on 25.10.2026. Only routing fields were recorded; filterState/audio
were not copied into reports. F42 remains open. Next step: separate the musical and control routes, then a limited
connectivity acceptance; tests F13/F29 still on a separate copy.

The official NeuralNote project describes exporting MIDI to a file and drag-and-drop:
https://github.com/DamRsn/NeuralNote . The documentation of the current branch does not replace reading the settings of
the installed version; the MIDI-through behavior of 2.1.0 was not verified.
