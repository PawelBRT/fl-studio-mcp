# FL Studio MCP knowledge base

A music knowledge base (style, harmony, melody, arrangement, sound, mixing, mastering, references, sampling, producer techniques) for different models, users and FL Studio projects. Example projects and personal profiles are not universal rules. Access from MCP: the `kb` tool (`search`, `read`, `list`). The base supports decisions; it is not a composition engine and not proof of listening quality.

The knowledge base is in English. The working method also includes the project owner's personal memory of listening verdicts; every user keeps their own, and none is included in this release.

## How to use
1. **Start with the current brief and `11-decyzje-produkcyjne.md`.** Apply a personal profile only when the project names it and the preference is confirmed. Do not guess a favourite genre from earlier jobs.
2. Find the chapter for the task (table below) and work by its **checklist**.
3. The numbers in these files are **starting points, not rules**. The final decision is made by the project owner's ears; verification comes from measurement (`audio_analyze`) and a loudness-matched comparison with a reference.
4. Where a chapter cites a source, the number comes from there (list in `99-zrodla.md`). General knowledge (music theory, studio practice) is marked as practice.
5. Measurements do not prove artistic value. Keep file correctness, signal measurement, listening judgement and user acceptance apart. State openly when nothing was listened to.
6. The current instruction takes precedence, then the project brief, then an explicitly named and confirmed profile. Examples and heuristics from the base must not override these.

| Task | File |
|---|---|
| Techno: how it differs from eurodance and trance, subgenres, layers, groove, arrangement, how producers work, checklist and list of mistakes (research with sources, 20.11.2026) | `24-techno-kompozycja-i-warsztat.md` |
| Practical technique cards: melody, groove, chopping, resampling, transitions | `20-karty-technik-i-instrukcje.md` |
| Six arrangement blueprints and the conditions for releasing a template | `21-blueprinty-i-przyszle-template.md` |
| Re-checked sources, corrections and learning path | `22-zrodla-i-korekty-researchu.md` |
| Exact notes and rhythms for an original eight-bar exercise | `przyklady/01-harmonia-i-groove.md` |
| Finding MIDI/sheet music, credits, identifying sounds and multiple references | `14-research-utworow-i-identyfikacja-brzmien.md` |
| Sampling, tempo/pitch, audio to MIDI, kick/bass | `15-sampling-audio-midi-i-rekonstrukcja.md` |
| Craft basics with exercises: rhythm, voices, synthesis and audio | `17-podstawy-warsztatu-i-cwiczenia.md` |
| David Guetta: sources, composition, kick/bass, remix and exercises | `18-david-guetta-warsztat.md` |
| Musical decisions, vocal fit, quality criteria | `11-decyzje-produkcyjne.md` |
| The whole process: from idea to master, map of the MCP tools | `01-proces-produkcji.md` |
| Scales, keys, chords, progressions, Camelot | `02-harmonia.md` |
| Melody, hook, bass line, groove | `03-melodia-bas-groove.md` |
| Structure, phrases, energy curve, transitions, genre templates | `04-aranzacja.md` |
| Synthesised sounds: bass, lead, pad, pluck, drums | `05-sound-design.md` |
| Mixing: gain staging, EQ, compression, sidechain, stereo, depth | `06-miks.md` |
| Mastering: platform levels, the chain in FL, verification | `07-mastering.md` |
| Analysing finished tracks (references) | `09-analiza-referencji.md` |
| Sources | `99-zrodla.md` |

Chapters 01, 09, 15 and 21 use tool names of the earlier broker and PostFader. Equivalents in the `fl-studio` server: `local/analyze_structure` -> `plan_check` (`structure`); `postfader/audio_analyze_file`, `audio_compare_files`, `audio_estimate_tempo_and_key` -> `audio_analyze` (`loudness`, `compare`, `tempo_key`); `local/arrangement_build`, `project_verify` -> `flp` (`build`, `verify`) and `music_run`; `postfader/fl_save_new_version` -> `fl_save_version`; `local/kb_search`, `kb_read` -> `kb`; `compose_*`, melody transcription and sound selection do not exist (the model supplies notes through MusicPlan).

Maintenance: record origin, date, scope and confidence. Measurements of recordings belong to references/projects, preferences to optional profiles. The main chapters hold theory and procedures. For a number give the method and unit. A source under a chapter does not mean it confirms every sentence of it.
