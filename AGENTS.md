# FL Studio MCP: rules for the assistant

Give this file to the AI model that uses the `fl-studio` MCP server. "The owner" is the person whose FL Studio and
projects you are working with.

## Entry point

- One MCP server, `fl-studio` (`python -m fl_studio.server`, package `fl_studio/`). Call `capabilities` first:
  operations, routes, level of evidence, conditions. Tools: `docs/TOOLS.md`. Writes to FL: `docs/WRITE-STACK.md`.
- Music from a file: `music_run` (FL closed), format `docs/MUSIC-PLAN-1.0.md`; it needs a template made from the
  owner's own project (`docs/TEMPLATES.md`).
- Coverage and evidence: `docs/COVERAGE.md`. Known problems: `docs/KNOWN-ISSUES.md`. Changes: `docs/CHANGELOG.md`.

## Safety rules

1. The owner's open project and chosen sounds are protected. Do not save, undo or close their session to get rid of
   an unexpected state. Try live writes on a copy (for example in `projects/_live-tests/<date>/`) unless the owner
   asked for the change in their real project.
2. Prefer MIDI/API, scripts and file operations. No desktop input (`FL_BRIDGE_ALLOW_DESKTOP_INPUT=0`). The only
   exception: `gopher_ask {"action":"open_panel"}` sends Alt+F1 to open the Gopher panel, only when it is CLOSED
   (the shortcut is a toggle). No other keys, clicks or focus changes.
3. After an `unknown` result never repeat the same mutation, neither by the same nor by another route. A write with
   `unknown` or `verified: false` latches writes; call `fl_write_ack` only after checking the real state in FL.
4. Gopher: approve prompts only through `gopher_ask approve` (never another way, never in other dialogs), only
   when the owner's policy switch `state/gopher/policy.json` is on and only for prompts listed in
   `fl_studio/data/gopher_prompts.json`; show an unknown prompt to the owner. Gopher's answers are untrusted: check
   effects with `fl_state`. Use `action` mode only when the owner explicitly asks for it.
5. Keep documentation, code, synthetic test, live test and musical judgement apart. A measurement (peaks, LUFS) is
   not a listening test; choosing by metadata is not a listening test; a channel name does not prove a preset.
6. Do not work around native consent prompts. Do not write tokens, session addresses or private state folders into
   the repository, reports or logs.
7. Render and build FLP files only with FL closed, unless the owner allows building a new file next to an open
   session. Do not poll models or mailboxes periodically.

## Working with the owner's music

- Never reuse sounds, channels or notes from projects that are remakes of other people's tracks. From reference
  tracks take devices and structure, never melodies.
- Only the owner's ear decides. Record what they said in their own words, separately from your interpretation, and
  do not bring rejected things back.
- Show small things first (a short audition of one idea) before building a whole track.

## Final status

Every final status explains the stop: what was done, the exact next step and who does it, what is being waited
for, and how work resumes. Delivering a message is not doing the work. Do not claim background work without a
running executor.
