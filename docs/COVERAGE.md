# Pokrycie: co serwer steruje, czym to dowiedziono i czego nie da się sterować (15.11.2026)

Raport końcowy etapu „sterowanie FL". Stan rejestru: 22 narzędzia, 121 operacji: 117 z dowodem `native_test`
(86 sprawdzonych na żywym FL 26.1.7, build 5654, i 31 narzędzi plikowych i analitycznych użytych naprawdę na prawdziwych
danych workspace), 0 z dowodem `synthetic_test`, 4 z dowodem `documented` (nie są wybieralne: surowe `channel.solo`, `automation.record_value`, `channels.rerollLoopStarterLoop` i `project.save`; dla `project.save` powiązanie z sesją (tytuł okna jedynego FL plus podpis zapisanego pliku) dowiedziono na żywo 16.11.2026 na kopii roboczej, ale operacja jest TRWALE wyłączona (decyzja właściciela 19.11.2026 po drugiej recenzji Codexa: powiązanie zapisuje, który plik serwer otworzył, a nie który FL ma otwarty; ręczne „Save as” zmienia cel bez śladu; zapis przez `fl_save_version`)). Próba przyjęcia 16.11.2026 przez strażnika zapisu (`acceptance7-b-20261116.json`, `acceptance7-c-trigger-20261116.json`) dowiodła i uczyniła wybieralnymi `pattern.move` (jeden krok; `verified` true tam, gdzie wiersze się różnią, `null` dla nieodróżnialnych), `channel.swing`, `general.main_swing` i `channel.trigger_note` (`verified` zostaje `null` z założenia), a odczyty `shuffle`, `shuffle_rec` i `channel_swing` mają dowód z `e1-*` i `e2-*` (jednostka swingu nie jest sprawdzona w interfejsie). `pattern.clone` i `arrangement.add_markers` przeszły próbę na żywo 15.11 i są wybieralne, ale weryfikowane tylko częściowo; `creative.prepare_piano_roll` przeszło próbę 15.11 i jest wybieralne, ale tylko dla kanałów z grupy wyświetlanej w Channel Rack, pozostałe są odrzucane przed zmianą. Wybieralnych zapisów na żywo: 48 z 52. Słownik: **dowód na żywo** = próba na działającym FL przez ten serwer, opisana w `docs/evidence/`;
**dowód na prawdziwych danych** (narzędzia plikowe, bez FL) = wywołanie przez funkcje narzędzia MCP na plikach z
workspace i porównanie z niezależnym obliczeniem lub wartością przypiętą (`FILE-TOOLS-EVIDENCE-20261115.md`, część
„Re-check po poprawkach"); to nie jest odsłuch; **atrapy** = tylko testy z fałszywym mostkiem lub plikami; **nie da się** = nie ma trasy albo
trasa nie została dowiedziona. Pomiar (piki, LUFS) i dobór metadanych nie są odsłuchem.

## a) Podsumowanie według obszaru

| Obszar | Trasa | Stan | Dowód |
|---|---|---|---|
| Odczyt stanu FL (`fl_state`, 25 zakresów) | MIDI | na żywo: 25 z 25 (`api_inventory` i `markers` odczytane na żywo 15.11; `channel_swing`, `shuffle` i `shuffle_rec` na żywo 16.11, jednostka swingu niesprawdzona w interfejsie) | `LIVE-ACCEPTANCE-20261113.md`, `-20261114.md` |
| Zapis miksera, kanałów, wtyczek (parametr, preset), patternów, sekwencera kroków, transportu, tempa, metrum, cofnij/ponów | MIDI | na żywo: 48 z 52 operacji zapisu (w tym `arrangement.add_markers` i `pattern.clone`, weryfikowane tylko częściowo, oraz `creative.prepare_piano_roll` tylko dla kanałów z wyświetlanej grupy), z odciskiem sesji, odczytem przed i po | `LIVE-ACCEPTANCE-20261113.md`, `-20261114.md` (próby 2, 3, 4, korekta po recenzji) |
| Solo bez utraty wyciszeń (`channel.solo_safe`) | MIDI (złożona) | na żywo | `LIVE-ACCEPTANCE-20261114.md` (próba 4) |
| Zapis nowej wersji projektu (`fl_save_version`) | MIDI | na żywo; zawartość pliku porównana `flp verify`, różnica stanu wtyczek nierozdzielona | `LIVE-ACCEPTANCE-20261114.md` (próba 2) |
| Otwarcie zapisanego FLP w działającym FL (`fl_open_project`) | plik + uruchomienie `FL64.exe` | na żywo; `verified` zawsze `null` (FL nie podaje ścieżki projektu, jest tylko podpis treści) | `LIVE-ACCEPTANCE-20261114.md` (próba 4 i korekta po recenzji) |
| Nuty i klipy playlisty w otwartym projekcie (`fl_edit_project`) | plik + otwarcie | na żywo, jedna pełna pętla: 11 → 12 patternów, tryb zapisu po wczytaniu wyłączony; treści nut nie da się odczytać z FL, dowodem jest plik | `LIVE-ACCEPTANCE-20261115.md`, `raw/edit-loop-20261115.json` |
| Gopher: `status`, `ask` (pytanie i akcja), `reply` | Gopher | na żywo | `LIVE-ACCEPTANCE-20261114.md` (próba 4), `GOPHER-COVERAGE-20261114.md` |
| Gopher: `approve` | Gopher | na żywo (jedna prośba „Allow review of project state?"), tylko z przełącznikiem polityki właściciela | `GOPHER-COVERAGE-20261114.md` (uzupełnienie), `raw/gopher-session2-20261114.json` |
| Gopher: `open_panel` (Alt+F1) | Gopher (PostMessage do okna FL) | na żywo, bez zmiany fokusu; poziom B (SendInput) niepotrzebny, nie sprawdzony | `LIVE-ACCEPTANCE-20261114.md` (próby nocą) |
| Gopher: `deny`, `new_chat`, `resolve` | Gopher | na żywo (15.11; `new_chat` na pustym czacie zwraca `ok: false`) | `LIVE-ACCEPTANCE-20261115.md` |
| Gopher w trybie akcji: kanał z wtyczką, efekt w slocie miksera, routing, sekwencer | Gopher | na żywo, potwierdzone odczytem MIDI | `GOPHER-COVERAGE-20261114.md` (sondy 2, 3, 5) |
| Gopher w trybie akcji: nuty, klipy playlisty, automatyzacja, znaczniki, preset | Gopher | nie da się (Gopher odmawia i podaje instrukcję ręczną) | `GOPHER-COVERAGE-20261114.md` (sondy 4, 6, 7, 8, uzupełnienie) |
| Plan, FLP, render, pomiar (`music_run`), w tym instrumenty z dawcy (MusicPlan 1.3) | render przy zamkniętym FL | na żywo (render natywny FL); surowe wyniki M1/M2 w lokalnym archiwum | `LIVE-ACCEPTANCE-20261114.md` (donor, nocą), `CHANGELOG.md` (13.11, M1/M2) |
| Budowa FLP offline (`flp build`), podmiana próbki, poziomy offline | pliki | render potwierdza poziomy i podmianę; `flp build` dodatkowo: plik z planu m1 jest bajt w bajt równy plikowi z renderu 13.11 | `CHANGELOG.md` (13.11), `docs/FLP-*.md` |
| Katalog Loopcloud (`samples_find`), `audio_prepare`, `audio_analyze`, `plan_check`, `kb`, `music_measure`, `music_validate`, `flp` (inspect, verify, build, scan_template, list_donor_channels, save_template), `sound_bank` (list, get, pick, verdict, audition) | pliki / analiza | na prawdziwych danych workspace (bez FL): 31 operacji; pierwsza próba 15.11 znalazła osiem błędów, po poprawkach powtórzona i przeszła (`bank.verdict` tylko na kopii banku, `bank.audition` jeden render na kopii banku) | `FILE-TOOLS-EVIDENCE-20261115.md`, `raw/file-tools-recheck-20261115.json`, `scripts/file_tools_recheck.py` |
| Nuty Piano Roll, klipy playlisty, klipy automatyzacji, znaczniki bezpośrednio na żywo | MIDI / Gopher | nie da się (zob. część c) | część c |

## b) Pełna tabela operacji (z rejestru)

Generowana: `python scripts/gen_coverage.py` (`--write` odświeża blok poniżej, `--check` sprawdza). Test
`tests/test_coverage_doc.py` pilnuje, żeby wklejony blok był aktualny. „Wybieralna" znaczy, że dowód jest wyższy niż
`documented` (operacja nie jest odrzucana z `EVIDENCE_TOO_LOW`); warunki chwili (FL działa, mostek) sprawdza
`capabilities`.

<!-- COVERAGE-TABLE:BEGIN (generated by scripts/gen_coverage.py, do not edit by hand) -->
| Operacja | Narzędzie | Dowód | Dowód na żywo (data, źródło) | Wybieralna | Powód, gdy nie |
|---|---|---|---|---|---|
| `music.validate` | `music_validate` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `music.run` | `music_run` | native_test | render natywny FL, zob. część a | tak |  |
| `music.measure` | `music_measure` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `kb.search` | `kb` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `kb.read` | `kb` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `samples.find` | `samples_find` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `samples.similar` | `samples_find` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `samples.details` | `samples_find` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `samples.tags` | `samples_find` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `samples.stats` | `samples_find` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `audio.prepare` | `audio_prepare` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `audio.slice` | `audio_prepare` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `audio.normalize` | `audio_prepare` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `connection` | `fl_state` | native_test | 2026-11-13, `docs/evidence/LIVE-ACCEPTANCE-20261113.md` | tak |  |
| `project` | `fl_state` | native_test | 2026-11-13, `docs/evidence/LIVE-ACCEPTANCE-20261113.md` | tak |  |
| `history` | `fl_state` | native_test | 2026-11-13, `docs/evidence/LIVE-ACCEPTANCE-20261113.md` | tak |  |
| `selection` | `fl_state` | native_test | 2026-11-13, `docs/evidence/LIVE-ACCEPTANCE-20261113.md` | tak |  |
| `mixer` | `fl_state` | native_test | 2026-11-13, `docs/evidence/LIVE-ACCEPTANCE-20261113.md` | tak |  |
| `mixer_track` | `fl_state` | native_test | 2026-11-13, `docs/evidence/LIVE-ACCEPTANCE-20261113.md` | tak |  |
| `peaks` | `fl_state` | native_test | 2026-11-13, `docs/evidence/LIVE-ACCEPTANCE-20261113.md` | tak |  |
| `channels` | `fl_state` | native_test | 2026-11-13, `docs/evidence/LIVE-ACCEPTANCE-20261113.md` | tak |  |
| `patterns` | `fl_state` | native_test | 2026-11-13, `docs/evidence/LIVE-ACCEPTANCE-20261113.md` | tak |  |
| `empty_pattern` | `fl_state` | native_test | 2026-11-13, `docs/evidence/LIVE-ACCEPTANCE-20261113.md` | tak |  |
| `playlist` | `fl_state` | native_test | 2026-11-13, `docs/evidence/LIVE-ACCEPTANCE-20261113.md` | tak |  |
| `sequencer` | `fl_state` | native_test | 2026-11-13, `docs/evidence/LIVE-ACCEPTANCE-20261113.md` | tak |  |
| `plugin_params` | `fl_state` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `plugin_scan` | `fl_state` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `preset_count` | `fl_state` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `presets` | `fl_state` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `current_preset` | `fl_state` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `pad_map` | `fl_state` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `piano_roll_target` | `fl_state` | native_test | 2026-11-13, `docs/evidence/LIVE-ACCEPTANCE-20261113.md` | tak |  |
| `shuffle` | `fl_state` | native_test | 2026-11-16, `docs/evidence/raw/e2-shuffle-096-final-20261116.json` | tak |  |
| `api_candidates` | `fl_state` | native_test | 2026-11-13, `docs/evidence/LIVE-ACCEPTANCE-20261113.md` | tak |  |
| `api_inventory` | `fl_state` | native_test | 2026-11-15, `docs/evidence/raw/bridge-reads-20261115.json` | tak |  |
| `markers` | `fl_state` | native_test | 2026-11-15, `docs/evidence/raw/bridge-reads-20261115.json` | tak |  |
| `channel_swing` | `fl_state` | native_test | 2026-11-16, `docs/evidence/raw/e2-shuffle-096-final-20261116.json` | tak |  |
| `shuffle_rec` | `fl_state` | native_test | 2026-11-16, `docs/evidence/raw/e2-shuffle-096-final-20261116.json` | tak |  |
| `mixer.volume` | `fl_set` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `mixer.pan` | `fl_set` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `mixer.mute` | `fl_set` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `mixer.solo` | `fl_set` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `mixer.arm` | `fl_set` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `mixer.color` | `fl_set` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `mixer.name` | `fl_set` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `mixer.stereo_separation` | `fl_set` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `mixer.send` | `fl_set` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `mixer.send_level` | `fl_set` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `mixer.volume_db` | `fl_set` | native_test | 2026-11-13, `docs/evidence/LIVE-ACCEPTANCE-20261113.md` | tak |  |
| `mixer.eq` | `fl_set` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `mixer.select_track` | `fl_set` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `channel.mix` | `fl_set` | native_test | 2026-11-13, `docs/evidence/LIVE-ACCEPTANCE-20261113.md` | tak |  |
| `channel.solo` | `fl_set` | documented |  | nie | live run 2026-11-14: un-soloing does not restore the previous mute state of other channels (channel 16 differed); not selectable until the side effect is handled |
| `channel.pitch` | `fl_set` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `channel.identity` | `fl_set` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `channel.select` | `fl_set` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `channel.route_to_mixer` | `fl_set` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `pattern.select` | `fl_patterns` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `pattern.identity` | `fl_patterns` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `pattern.length` | `fl_patterns` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `playlist.identity` | `fl_patterns` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `playlist.state` | `fl_patterns` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `sequencer.set` | `fl_patterns` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `transport.playing` | `fl_transport` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `transport.stop` | `fl_transport` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `transport.song_position` | `fl_transport` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `transport.loop_mode` | `fl_transport` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `transport.tempo` | `fl_transport` | native_test | 2026-11-13, `docs/evidence/LIVE-ACCEPTANCE-20261113.md` | tak |  |
| `transport.recording` | `fl_transport` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `transport.metronome` | `fl_transport` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `transport.precount` | `fl_transport` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `project.time_signature_numerator` | `fl_transport` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `project.undo` | `fl_transport` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `project.redo` | `fl_transport` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `plugin.param` | `fl_set` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `plugin.param_display` | `fl_set` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `plugin.param_option` | `fl_set` | native_test | 2026-11-15, `docs/evidence/LIVE-ACCEPTANCE-20261115.md` | tak |  |
| `plugin.select_preset` | `fl_set` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `project.save_new_version` | `fl_save_version` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `session.write_mode` | `fl_write_mode` | native_test | 2026-11-13, `docs/evidence/LIVE-ACCEPTANCE-20261113.md` | tak |  |
| `arrangement.add_markers` | `fl_patterns` | native_test | 2026-11-15, `docs/evidence/raw/live-trial6c-20261115.json` | tak |  |
| `automation.record_value` | `fl_set` | documented |  | nie | live run 2026-11-15 (docs/evidence/LIVE-ACCEPTANCE-20261115.md, raw/automation-record-20261115*.json): the handler refuses unless FL is BOTH playing and in record mode ('automation capture requires active playback', then 'requires FL recording to be enabled'); with record mode on, starting playback through the bridge did not verify as playing (the precount countdown is the likely cause, unconfirmed) and the stack latched. The handler also hard-codes verified=false and the automation point is unobservable. Not proven; not selectable through any MCP tool. Update 2026-11-15 (raw/automation-record-20261115-ordered.json): with the order precount off, playing, recording on while playing, the call worked once; only fl_studio.composite (fl_set automation.record) may use it, with the narrow documented allowance, and ignores the hard-coded verified=false only when the proofs in bridge_verified_ignored_when hold |
| `channel.trigger_note` | `fl_set` | native_test | 2026-11-16, `docs/evidence/raw/acceptance7-c-trigger-20261116.json` | tak |  |
| `channels.rerollLoopStarterLoop` | `fl_set` | documented |  | nie | live run 2026-11-20 on a copy of FL's factory template 'Launch Loop Starter.flp' (docs/evidence/raw/e10-loop-starter-reroll-20261120.json): the template holds one plain sampler and FL answers channels.rerollLoopStarterLoop(0, True) with 'Index out of range'; nothing changed. Loop Starter loops come into being only through the Loop Starter panel (no API creates or detects them), so the operation cannot be proven without manual setup in FL; non-selectable |
| `pattern.clone` | `fl_patterns` | native_test | 2026-11-15, `docs/evidence/raw/live-trial6c-20261115.json` | tak |  |
| `pattern.move` | `fl_patterns` | native_test | 2026-11-19, `docs/evidence/raw/acceptance8-c-20261119.json` | tak |  |
| `channel.swing` | `fl_set` | native_test | 2026-11-19, `docs/evidence/raw/acceptance8-c-20261119.json` | tak |  |
| `general.main_swing` | `fl_set` | native_test | 2026-11-16, `docs/evidence/raw/acceptance7-b-20261116.json` | tak |  |
| `project.save` | `fl_save_project` | documented |  | nie | permanently non-selectable (decision 2026-11-19 after the second Codex review): the binding records the file the server opened, not the file FL has open; a manual Save as inside the same session changes the target without a trace and FPT_Save would overwrite it; FL exposes no project path. Live runs on scratch copies (docs/evidence/raw/acceptance7-b-20261116.json, acceptance8-c-20261119.json) show the guards working for the cases they cover. Use fl_save_version. |
| `creative.prepare_piano_roll` | `fl_patterns` | native_test | 2026-11-19, `docs/evidence/raw/live-trial6-r-20261119.json` | tak |  |
| `gopher.status` | `gopher_ask` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `gopher.ask` | `gopher_ask` | native_test | 2026-11-14, `docs/evidence/GOPHER-COVERAGE-20261114.md` | tak |  |
| `gopher.reply` | `gopher_ask` | native_test | 2026-11-14, `docs/evidence/GOPHER-COVERAGE-20261114.md` | tak |  |
| `gopher.new_chat` | `gopher_ask` | native_test | 2026-11-15, `docs/evidence/LIVE-ACCEPTANCE-20261115.md` | tak |  |
| `gopher.resolve` | `gopher_ask` | native_test | 2026-11-15, `docs/evidence/LIVE-ACCEPTANCE-20261115.md` | tak |  |
| `gopher.approve` | `gopher_ask` | native_test | 2026-11-14, `docs/evidence/GOPHER-COVERAGE-20261114.md` | tak |  |
| `gopher.open_panel` | `gopher_ask` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `gopher.deny` | `gopher_ask` | native_test | 2026-11-15, `docs/evidence/LIVE-ACCEPTANCE-20261115.md` | tak |  |
| `audio.bars` | `audio_analyze` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `audio.loudness` | `audio_analyze` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `audio.compare` | `audio_analyze` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `audio.masking` | `audio_analyze` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `audio.tempo_key` | `audio_analyze` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `flp.inspect` | `flp` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `flp.verify` | `flp` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `flp.build` | `flp` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `flp.scan_template` | `flp` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `flp.list_donor_channels` | `flp` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `flp.save_template` | `flp` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `plan.preflight` | `plan_check` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `plan.harmony` | `plan_check` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `plan.structure` | `plan_check` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `open` | `fl_open_project` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `edit_notes` | `fl_edit_project` | native_test | 2026-11-15, `docs/evidence/LIVE-ACCEPTANCE-20261115.md` | tak |  |
| `channel.solo_safe` | `fl_set` | native_test | 2026-11-14, `docs/evidence/LIVE-ACCEPTANCE-20261114.md` | tak |  |
| `automation.record` | `fl_set` | native_test | 2026-11-15, `docs/evidence/LIVE-ACCEPTANCE-20261115.md` | tak |  |
| `bank.list` | `sound_bank` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `bank.get` | `sound_bank` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `bank.audition` | `sound_bank` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `bank.verdict` | `sound_bank` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
| `bank.pick` | `sound_bank` | native_test | 2026-11-15, `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` | tak |  |
<!-- COVERAGE-TABLE:END -->

Decyzja z 15.11 o `channel.trigger_note`: mostek potwierdził wysłanie nuty i jej wyłączenie (próba 4, 14.11), ale
skutku nie da się odczytać, więc `verified` byłoby zawsze `null`. Zostaje `documented` (niewybieralna), bo daje
tylko dźwięk w otwartym projekcie, którego model nie usłyszy, a jej dopuszczenie nic nie dowodzi. Do zmiany tylko
na wyraźną prośbę właściciela.

## c) Czego nie da się sterować

| Czego | Dlaczego | Najbliższe obejście |
|---|---|---|
| Nuty w Piano Roll na żywo | wymagają skrótu klawiszowego z pulpitu; polityka (`FL_BRIDGE_ALLOW_DESKTOP_INPUT=0`) go wyłącza; Gopher odmawia (sonda 4) | `fl_edit_project`: zapis nowej wersji, edycja pliku, ponowne otwarcie (dowód 15.11) albo `music_run` przy zamkniętym FL |
| Klipy playlisty na żywo | brak komendy mostka; Gopher odmawia (sonda 6); `fl_state playlist` czyta tylko listę ścieżek | `fl_edit_project` (klipy w pliku) |
| Klipy automatyzacji | brak dowiedzionej trasy dla klipów (format zdarzeń 234 i 227 nieznany); zdarzenia automatyzacji 223 i 216 są odczytane z jednej pary plików zapisanych przez FL i zapisywane offline (`docs/FLP-AUTOMATION-EVENTS.md`), czy FL je stosuje, rozstrzygnie render; Gopher odmawia (sonda 7) | render zapisanego pliku z MusicPlan 1.5 `automation` |
| `automation.record_value` | uchwyt odmawia, dopóki FL nie gra ORAZ nie jest w trybie nagrywania; kolejność precount wyłączony, odtwarzanie, nagrywanie w trakcie odtwarzania zadziałała 15.11 (`raw/automation-record-20261115-ordered.json`); `fl_set automation.record` składa ją w jedną operację (próba na żywo 15.11, `native_test`); mostek na sztywno zgłasza `verified=false`, więc zdarzenie widać tylko w zapisanym pliku | próba nadzorcy na żywo |
| Czasy znaczników (`arrangement.add_markers`) | zapis działa i jest wybieralny (próba na żywo 15.11: licznik i nazwy potwierdzone odczytem `fl_state markers`; historia cofania urosła o 3, nie o 2, więc cofania nie próbowano); CZASÓW znaczników nie da się odczytać, `verified_complete` jest false | brak dla czasów; Gopher też odmawia (sonda 8) |
| Render otwartej sesji | FL nie renderuje z poziomu mostka, Gopher też nie; render wymaga zamkniętego FL | zapis nowej wersji (`fl_save_version`), potem `music_run`/render zapisanego pliku przy zamkniętym FL |
| Zmiana kolejności i usuwanie slotów efektów, usuwanie patternów, usuwanie kanałów, wczytanie próbki do kanału, klipy playlisty, czasy znaczników | spis API FL 26.1.7 (`raw/bridge-reads-20261115.json`) nie zawiera odpowiednich funkcji (zob. `KNOWN-ISSUES.md`); klonowanie patternów (`pattern.clone`) dodała faza 2 skryptu i działa na żywo (15.11, liczba i kolejność dotychczasowych patternów, treść kopii niesprawdzona); `pattern.move` działa od 16.11 jako jeden krok o jedno miejsce (próba przez strażnika na kopii 16.11) | ręcznie w FL; w pliku: zbudować projekt od nowa |
| Głośność wstawki miksera powyżej wartości domyślnej, offline | w pliku dowiedziona tylko skala w dół (raw/16000, 12800 = 0 dB); brak dowodu wartości powyżej | `audio_prepare normalize` (głośniejsza próbka) lub zapis na żywo `mixer.volume` |
| Surowe `channel.solo` | zdjęcie solo nie przywraca wcześniejszych wyciszeń (kanał 16) | `channel.solo_safe` |
| `channels.rerollLoopStarterLoop` | próba 20.11 na kopii fabrycznego szablonu „Launch Loop Starter": FL odpowiada `Index out of range`; pętle Loop Startera powstają tylko w jego panelu, API ich nie tworzy ani nie rozpoznaje | ręcznie w FL (przycisk kostki w Loop Starterze) |
| `shuffle` w `fl_state` | brak `channels.getShuffle` w FL 26.1.7 (F48); odczyt idzie przez `channels.getSwing()` (od 16.11) | `shuffle_rec` pokazuje wartość natywną |
| FL Remote | nie jest osobną trasą: to to samo API MIDI skryptu, a skróty klawiszowe to globalne wejście z pulpitu | brak |

## d) Koszty i ograniczenia

- Jeden strzeżony zapis trwa ok. 7 s (ping, odczyt przed, zapis, odczyt po; każde wywołanie MIDI 0,8-2 s).
- Jedna mutacja naraz między procesami: blokada systemowa `state/mutation.lock`; zajęta daje `BUSY`.
- Port MIDI jest współdzielony: zwalniany po 15 s bezczynności (`FL_BRIDGE_IDLE_RELEASE_S`) i nigdy w trakcie
  wieloetapowej operacji; zajęty port czeka do 20 s (`FL_BRIDGE_PORT_WAIT_S`), potem `PORT_OWNED`.
- Każde wczytanie projektu resetuje tryb zapisu mostka (po `fl_open_project` i `fl_edit_project` trzeba włączyć
  `fl_write_mode` od nowa) i historię cofania; okna wtyczek są zamykane.
- `fl_edit_project` zostawia dwa pliki (zapisana wersja i edytowana) i wymaga projektu zapisanego oraz czystego.
- Odpowiedzi `fl_state`, `samples_find`, `flp` i `gopher_ask` większe niż `max_chars` (domyślnie 20000) wracają jako
  widok z `truncated=true`; wewnętrzne kontrole serwera czytają pełny wynik (błąd z 15.11 naprawiony, zob.
  `KNOWN-ISSUES.md`).
- Zatwierdzanie próśb Gophera (`approve`) działa tylko przy włączonym przełączniku polityki właściciela
  (`state/gopher/policy.json`) i tylko dla monitów z listy `fl_studio/data/gopher_prompts.json`.
- FL 2026 nie pamięta otwartego panelu Gophera między uruchomieniami; służy do tego `gopher_ask open_panel`.
- Tożsamość otwartego projektu nie jest dowodliwa: `fl_open_project` i `fl_edit_project` zwracają `verified: null`,
  `identity_proof: "none"` i `signature_match` (podpis treści).
- Treść nut i klipów playlisty nie jest czytelna z żywego FL: dowodem jest plik i liczba patternów.
- Po wyniku `unknown` albo `applied` z `verified: false` wszystkie zapisy są zablokowane do `fl_write_ack`.

## e) Czego potrzeba od właściciela na następny etap

1. Dwa lub trzy projekty zapisane przez FL (nie zbudowane offline) z prostą, znaną automatyzacją: np. klip głośności
   wstawki miksera od 0 do 1 na jednym takcie, ten sam dla innej wstawki i klip z trzema punktami; podać, co
   dokładnie narysowano. Bez nich automatyzacji w pliku nie da się zapisać (zob. `docs/FLP-DONOR-CHANNELS.md`).
2. Ocena odsłuchowa studiów (model mierzy, ale nie słucha) i uwagi, które mają wejść do pętli sprzężenia zwrotnego.
3. Wybór presetów i próbek z odsłuchu do banku brzmień oraz projekty-szablony (w tym Growler).

Some files cited here are not included in the public release / część cytowanych plików jest poza wydaniem publicznym.
