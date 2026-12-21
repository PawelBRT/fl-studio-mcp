# One guarded write stack (stage C)

Design by Claude Code, 13.11.2026. Input: `docs/BRIDGE-WRITE-CONTRACTS.md`
and `fl_studio/data/bridge_write_contracts.json` (47 non-read commands).
Replaces, for the new server, the two Python writer stacks of postfader
(`verified_writer` and `performance.TrackBController`) and the broker's
`write_policy`. The bridge script inside FL is not changed.

## What the catalogue showed

- At the bridge, `session_fingerprint` and `expected_before` are **skipped
  when omitted** for almost every command. Safety today comes from the Python
  layers and the broker policy, not from the bridge.
- A refusal does not always mean nothing changed. Only a failure before the
  handler runs is "not executed".
- Writes are never replayed by the client; a timeout is an unknown outcome.
- Write mode is one global flag, reset by every project load.
- Piano-roll notes are not a bridge command; they need a desktop hotkey that
  policy disables. Live note writing is therefore not offered here. Notes go
  through the offline FLP builder (`music_run`).

## Rules (enforced in one place, `fl_studio/write.py`)

1. **Guards are mandatory.** Every write must carry the session fingerprint
   the caller observed, and `expected_before` wherever the command accepts
   one. The writer refuses (`GUARD_MISSING`) before anything is sent. Identity
   arguments (`mixer_target`, `mixer_destination_target`, `target_fingerprint`,
   `parameter_name`, `channel_fingerprint`, `expected_digest`) are mandatory
   wherever the contract lists them.
2. **Fresh pre-read.** Before sending, the writer pings, compares the live
   session with the caller's (`SESSION_CHANGED`), checks write mode is on
   (`WRITE_MODE_OFF`), and requires the bridge source hash to equal the
   catalogue's `source_sha256` (`BRIDGE_SOURCE_MISMATCH`: the contracts were
   extracted from a different script, so nothing is sent).
   - **Local pre-check (`before_checks`).** Where the rules map an
     `expected_before` key (or, for `sequencer.set`, the `expected_digest`
     argument) with certainty onto a field of the operation's independent
     read, the writer reads it and compares it with the caller's value using
     the verify rule's comparison kind and tolerance. A mismatch is the local
     refusal `STALE_EXPECTATION` (nothing sent, no latch; the receipt's
     `before_check` shows expected and actual). A field the read does not
     report refuses with `PREREAD_FAILED`. Operations without a certain
     mapping (`mixer.select_track`, `channel.select`, `plugin.set_param`,
     `plugin.set_param_display`, `project.save_new_version`, `session.set_write_mode`, markers,
     automation, trigger_note, reroll) skip the pre-check.
   - **Every read used as evidence is bound to the guarded session.** The
     envelope of the pre-check read and of the post-read must carry the
     session the write is guarded with and an accepted bridge source hash;
     otherwise the pre-check refuses (`SESSION_CHANGED` /
     `BRIDGE_SOURCE_MISMATCH`) and the post-read counts as failed
     (`verified: false`, latch). After a write error no read is made at all.
3. **Send once.** No retry, no alternative route.
4. **Classify by where it failed.**
   - `refused`: the client proves the handler was not entered (write-mode
     gate, stale target session, port owned), a TYPED bridge structure
     proves it (4a) or the writer refused locally.
   - `applied`: the bridge answered ok with its own readback.
   - `unknown`: timeout, dropped link, identity mismatch, any `ok:false` from
     inside a handler unless a typed proof (4a) says it did nothing, an ok
     answer whose own outcome field says unknown or not reached
     (`plugin.select_preset`), and an ok answer whose execution proof is
     missing or wrong (`PROOF_MISSING` / `PROOF_MISMATCH`, point 5a).
   - 4a. **Typed proof only (`providers/midi._classify_write_error`, the one
     place that may turn a failed write into `refused`).** A rejection from
     inside the handler stays `unknown` and latches, whatever its text says
     (a "precondition failed ... nothing was changed" message is NOT proof: the
     bridge reports it with `handler_steps_started >= 1`, and the setter may
     already have run in the handler's first step). Only these count:
     - mixer: a `mixer_outcome` for this command, this request (strict-int
       `request_id`) and the guarded session (`original_session`) with the
       bridge's explicit before-handler values `status: refused`,
       `outcome: not_executed`, `stage: before_handler`, `verified: false`
       and strict-int `handler_steps_started == 0` and
       `handler_yields_completed == 0` (a bool is not an int);
     - plug-in parameter: a `parameter_outcome` for this command, request and
       session at `stage: validation` with strict-int `setter_calls_started`
       and `restore_calls_started` both 0. The receipt says "no setter
       call", which is weaker than "handler not entered";
     - the client's own proofs (request never transmitted, port owned,
       protocol mismatch, `BridgeStaleTargetError`) and the dispatch-level
       gate text when no typed structure is present.
     A missing, malformed or foreign structure (other command, request or
     session) is `unknown`. A merely stale expectation is caught before the
     send by the local pre-check (point 2), so it no longer needs to be
     reconstructed from the bridge's answer.
5. **Independent post-read.** Where the contract names an independent read,
   the writer reads it and compares with the requested value using the
   contract's tolerance. Result `verified: true | false | null` (null when
   the contract has no independent read; the receipt says so). When the
   verify rule covers only part of the arguments (`not_independently_checked`),
   the receipt carries `verified_complete: false`: `verified` then speaks for
   the checked part only, and the `summary` text says "partially verified".
   - 5a. **Execution proof.** For the operations whose live receipts carry one
     (`proof` section of `write_rules.json`; mirrors the old stack's
     `mixer_identity.proof_metadata` and `parameter_identity.proof_metadata`):
     mixer operations must report plan guard version 2, the precondition
     applied, the start identity of the target (both ends for sends) equal to
     `expected_before.mixer_target` / `mixer_destination_target`; plug-in
     parameter operations must report identity guard version 1, applied and
     stable, and echo the target fingerprint and parameter name. A missing or
     failing proof on an otherwise ok answer is outcome `unknown`
     (`PROOF_MISSING` / `PROOF_MISMATCH`) with the latch; no post-read is
     made. The receipt carries `execution_proof` with each row. `plugin.set_param_option` carries the same proof (live 2026-11-15).
6. **Latch after doubt.** `unknown`, or `applied` with `verified: false`,
   writes a latch file (`state/write-latch.json` under the workspace, with
   the receipt). While the latch exists every write is refused
   (`WRITES_LATCHED`). Only the explicit `fl_write_ack` tool clears it, and
   it needs the latch id. Reads keep working so the state can be inspected.
7. **Evidence is honest.** Operations are registered with evidence
   `synthetic_test` until exercised on live FL through this stack (then `native_test`, listed with date and
   source in `fl_studio/data/native_evidence.json`). The three
   commands whose handlers hard-code `verified=false`
   (`arrangement.add_markers`, `automation.record_value`,
   `channels.rerollLoopStarterLoop`) and `channel.trigger_note` are registered
   as `documented` and therefore not selectable by default, as is raw `channel.solo`
   (live finding; the reason of each is its `evidence_reason`, see `docs/COVERAGE.md`).
8. **Write mode is never switched implicitly.** `fl_write_mode` is its own
   tool; enabling requires the observed session fingerprint and is confirmed
   by a second ping, not by the command echo. The writer never calls it.
9. **Receipts.** Every attempt, including local refusals, appends one JSON
   line to `state/write-log.jsonl`: time, operation, command, args, guards,
   pre-read, outcome, bridge result or error, post-read, verified, latch id.

## One mutation lock

Every mutating path takes one lock: `GuardedWriter.write`, `set_write_mode`,
`ack`, `latch_now` (best effort: a busy lock never prevents a latch),
`channel.solo_safe` as a whole, Gopher `action` sends and `fl_open_project`
from the latch check to the final proof. It is a process-wide re-entrant lock
(`write.mutation_lock`, depth-counted) plus an OS advisory lock on byte 0 of
`state/mutation.lock` (`msvcrt.locking` LK_NBLCK on Windows, `fcntl.flock`
elsewhere) held for the whole critical section. The operating system drops it
when the process exits or dies: no stale detection, no PID check, the file is
never deleted. The pid and timestamp written into it after locking are
diagnostics only and are never read back. The wait is a hard deadline
(`MUTATION_WAIT_S`, 5 s, `time.monotonic()`); past it the caller is
refused with `BUSY` (a receipt line for writes) and nothing is sent. It does
NOT exclude a manual change inside FL, nor a process that does not use it.

## Operations and tools

Each operation is one registry entry generated from the catalogue: command,
argument spec, mandatory guards, independent read and comparison rule. No
per-command Python function.

| Tool | Operations (bridge commands) |
|---|---|
| `fl_write_mode` | session.set_write_mode |
| `fl_set` | mixer.set_* (volume, volume_db, pan, mute, solo, arm, color, stereo_separation, name, eq, send, send_level), mixer.select_track, channel.set_mix / set_solo / set_pitch / set_identity / select / route_to_mixer, channel.swing (documented), general.main_shuffle_set = operacja `general.main_swing` (documented; swing główny Channel Rack), plugin.set_param / set_param_display / set_param_option, plugin.select_preset |
| `fl_patterns` | pattern.select / set_identity / set_length, playlist.set_identity / set_state, sequencer.set, pattern.clone / pattern.move (jeden krok, argument `direction`; od 19.11.2026 tylko przy aktywnej grupie „All patterns”, sprawdzenie zaznaczenia w całej dziedzinie w jednym wywołaniu z ruchem) / creative.prepare_piano_roll (tylko kanały z wyświetlanej grupy; indeks globalny jawnie) |
| `fl_transport` | transport.set_playing / stop / set_song_position / set_loop_mode / set_tempo / set_recording / set_metronome / set_precount, project.set_time_signature_numerator, project.undo / redo |
| `fl_save_version` | project.save_new_version, then `flp.verify` of the saved file when the path is readable |
| `fl_save_project` | project.save (documented, PERMANENTLY disabled through MCP: owner's decision 19.11.2026 after the second Codex review; the binding records the file the server opened, not the file FL has open, so a manual Save as to a same-named file in another folder would redirect the overwrite; use `fl_save_version`; the code stays for in-process scratch-copy trials): OVERWRITES the project file; `fl_studio/project_save.py` pins the file by content signature and, since 16.11.2026, by the title of the one running FL window (`fl_studio/fl_window.py`; read-only), needs, as a necessary condition only (not proof of the open path), the full path from a load done by `fl_open_project` (it records session fingerprint -> resolved path in `session-binding.json` of the state directory, `fl_studio/session_binding.py`; otherwise `SESSION_NOT_BOUND`, nothing sent), checks the proof again after the send and requires the saved file to match the live project (`SESSION_NOT_BOUND` / `FILE_CONTENT_MISMATCH` / `POSTREAD_FAILED` are unknown + latch), and compares the file before and after (a changed size or sha256 counts, a new mtime alone does not; a separate tool so that `fl_save_version` keeps its "never overwrites" contract) |
| `fl_write_ack` | clears the latch |

Tool call shape: `fl_set(operation, args, session_fingerprint, expected_before)`
where `operation` is the short name (`mixer.volume_db`). `capabilities`
lists every operation with its argument spec and required guards, so a model
never has to guess.

## Kroki poza pojedynczym zapisem (14.11.2026)

- Odczyt bazowy (15.11, faza 2 skryptu): reguła `verify.baseline` (`write_rules.json`) każe writerowi wykonać odczyt weryfikujący
  także jeden raz PRZED wysłaniem (odczyt związany z sesją jak inne; jego błąd to odmowa `PREREAD_FAILED` bez wysłania) i podać go
  sprawdzeniom: `count` z `from_baseline` + `add_len_of_arg`, `markers_added` (multizbiór nazw), `pattern_moved` (od 16.11 jeden krok:
  cel = `pattern` + `direction`, dwa sąsiednie wiersze (nazwa, kolor, długość) zamieniają się miejscami; gdy te dwa wiersze wyglądają
  tak samo, wiersz ma `indeterminate` i werdykt to `null`, nigdy `true`). Pole `scale` w sprawdzeniu `exact` liczy oczekiwaną wartość
  jako `round(arg * scale)` (surowe jednostki natywne, `channel.swing` i `general.main_swing`: 128). Wpis operacji może mieć `short`
  (nazwa krótka inna niż wynikająca z komendy: `general.main_swing` dla `general.main_shuffle_set`). `verify.unchecked_always` zawsze trafia na listę niesprawdzonego, a sprawdzenie może
  zgłosić `partial` (identyczne wzorce) z tym samym skutkiem. Rodzaj `singleton_list` porównuje listę jednoelementową.
  `arrangement.add_markers` używa tego i `bridge_verified_ignored_when` (dowód `names_verified`, czasy niesprawdzone).
- Reguła `bridge_verified_ignored_when` (`write_rules.json`, 15.11, `automation.record_value` i `arrangement.add_markers`): mostek na sztywno
  zwraca `verified: false`, bo FL nie ma odczytu punktów automatyzacji. Writer odkłada to na bok (paragon: `outcome`
  `applied`, `verified` `null`, `verified_complete` `false`, `not_independently_checked: ["automation_point"]`,
  `bridge_verified_ignored`) tylko, gdy wszystkie dowody z reguły zachodzą w wyniku mostka
  (`control_value_verified` i `capture_conditions_held` prawdziwe, `after_normalized` w granicach 0,003 od żądania);
  w przeciwnym razie `verified: false` i zwykły zatrzask. `fl_studio.composite.automation_record` (`fl_set
  automation.record`) trzyma blokadę mutacji i most przez cały przebieg i nie omija writera.

- `fl_studio/composite.py`: `channel.solo_safe` (patrz `docs/TOOLS.md`) składa kilka zapisów przez ten sam
  `GuardedWriter`. Jedyny sposób na obniżenie progu dowodu to słowo kluczowe `allow_documented_for`
  w `GuardedWriter.write`: dozwolone tylko dla `channel.set_solo` i `automation.record_value`
  (`DOCUMENTED_ALLOWED`), każde tylko dla własnej komendy (`DOCUMENTED_NOT_ALLOWED` inaczej). `min_evidence` (też tylko słowo kluczowe, dla skryptów prób
  na żywo) ustawia próg wprost. Ani narzędzia MCP, ani `tools.py` / `server.py` ich nie przekazują
  (test sprawdza podpisy, schematy i tekst źródeł); paragon niesie `evidence_floor`, gdy próg obniżono.
- `fl_open_project` nie wysyła komendy mostka: uruchamia plik wykonywalny FL i zapisuje paragon
  `project_open` przez `GuardedWriter.record`; niepotwierdzone wczytanie zakłada tę samą blokadę. Cała próba
  (od sprawdzenia blokady do końcowego dowodu) trzyma wspólny zamek mutacji. FL nie udostępnia odczytu ścieżki
  wczytanego projektu, więc wynik to `verified: null`, `identity_proof: "none"` i `signature_match` (podpis treści);
  kopia pliku o tej samej treści jest nieodróżnialna.

## Comparison rules

Generated from the catalogue's `independent_read`: a path into the read
result and a kind (`exact`, `number` with tolerance, `bool`, `text`). Where
the catalogue marks a doubt, the rule is `null` and the receipt reports
`verified: null` rather than inventing a check.

## Tests (no FL)

Fake client implementing `call(command, **args)` with scripted answers.
Required cases: every tool refuses without session / expected_before /
identity args; session changed; write mode off; bridge hash mismatch; applied
and verified; applied but post-read differs (latch); timeout (latch, no second
send: assert exactly one write call); handler-not-entered refusal (no latch); typed refusal 4a (a typed
before-handler proof: refused, no latch; missing, malformed, foreign or bool-counter structures: unknown and
latch); STALE_EXPECTATION before the send; session-bound reads; execution proof missing/mismatch; BUSY;
latch blocks the next write and survives a new writer instance; ack with a
wrong id refused; the generated registry covers all 47 commands exactly once
(or lists the deliberate exclusions); no write command is reachable through
`providers/midi.MidiBridge.read`.

## Not in this stage

Batches, plans and atomic multi-writes. One write per call until the single
path has native evidence.
