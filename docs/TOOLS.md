# Narzędzia MCP serwera `fl_studio.server`

Uruchomienie: `python -m fl_studio.server` (stdio). Każde narzędzie zwraca obiekt JSON.
Błąd to zawsze `{"ok": false, "code": "...", "message": "..."}`; błąd mostka MIDI
dodatkowo ma `outcome` (`refused`, `failed`, `unknown`) i nigdy nie jest ponawiany.
Dowody: `documented` = tylko dokumentacja lub kod (operacja domyślnie niewybieralna), `synthetic_test` = test na atrapach, `native_test` = sprawdzone na żywo.

| Narzędzie | Zakres | Zapis |
|---|---|---|
| `capabilities` | przegląd; `tool` = operacje z dowodami; `operation` = argumenty, strażniki, dowód | nie |
| `fl_state` | odczyt stanu FL przez mostek MIDI | nie |
| `music_validate` | walidacja MusicPlan | nie |
| `music_run` | plan, FLP, render, pomiar (FL zamknięty) | `projects/_runs/` |
| `music_measure` | pomiar pliku WAV | nie |
| `kb` | baza wiedzy | nie |
| `samples_find` | katalog Loopcloud (tylko odczyt) | nie |
| `audio_prepare` | cięcie, przygotowanie i normalizacja próbek | `projects/_prepared/` |
| `fl_write_mode` | przełącznik trybu zapisu mostka (osobno, nigdy domyślnie) | stan mostka |
| `fl_set` | zapis miksera, kanałów i wtyczek na żywo (30 operacji, w tym złożone `channel.solo_safe` i `automation.record` oraz `channel.swing` i `general.main_swing` (swing głównego Channel Rack), oba wybieralne od 16.11.2026) | otwarty projekt FL |
| `fl_patterns` | zapis patternów, playlisty i sekwencera kroków (7) oraz od fazy 2 skryptu `pattern.clone`, `pattern.move` (jeden krok, wybieralne od 16.11.2026) i nawigacja `creative.prepare_piano_roll` (3; `prepare_piano_roll` tylko dla kanałów z wyświetlanej grupy) | otwarty projekt FL |
| `fl_transport` | transport, tempo, metrum, cofnij/ponów (11) | otwarty projekt FL |
| `fl_save_version` | zapis nowej wersji projektu | nowy plik FLP |
| `fl_save_project` | zwykły zapis otwartego projektu: NADPISUJE plik projektu (`project.save`, `documented`: TRWALE WYŁĄCZONE, zawsze odrzucane przez MCP jako `EVIDENCE_TOO_LOW`, decyzja właściciela 19.11.2026; do zapisu używaj `fl_save_version`, który nigdy nie nadpisuje); tylko na wyraźną prośbę użytkownika, nigdy na projekcie właściciela, żeby usunąć nieoczekiwany stan (AGENTS.md reguła 1) | plik FLP projektu |
| `fl_open_project` | otwarcie zapisanego FLP w FL przez uruchomienie `FL64.exe "<plik>"` (bez wejścia z pulpitu) | otwarty projekt FL |
| `fl_edit_project` | nuty i klipy playlisty w otwartym projekcie: zapis wersji, edycja pliku, ponowne otwarcie (`docs/EDIT-LOOP.md`) | dwa nowe pliki FLP, otwarty projekt FL |
| `fl_write_ack` | zdjęcie blokady zapisu (latch) po wątpliwym wyniku | `state/` |
| `gopher_ask` | panel Gophera przez drzewo dostępności (status, pytanie/akcja, odpowiedź, nowy czat, zamknięcie, otwarcie panelu) | czat Gophera; w trybie akcji projekt FL |
| `flp` | inspect / verify / build / scan_template / list_donor_channels / save_template plików FLP wewnątrz workspace | nowy plik FLP tylko przy `build` z `dry_run: false`; `save_template` zapisuje nowy deskryptor w `templates/` |
| `plan_check` | preflight zasobów, przegląd harmonii, struktura taktów | nie |
| `audio_analyze` | pomiary WAV: takty, głośność, porównanie, maskowanie, tempo i tonacja | nie |
| `sound_bank` | bank brzmień: lista, odczyt, odsłuch (FL zamknięty), werdykty właściciela, wybór dla roli (`docs/SOUND-BANK.md`) | `sounds/bank.json`, `projects/_bank/` |

## capabilities

Trzy poziomy, każdy mieści się w limicie wyniku narzędzia klienta (testy pilnują rozmiaru na prawdziwym
rejestrze: przegląd < 12 000 znaków, jedno narzędzie < 15 000):

1. `{}`: przegląd. Dla każdego narzędzia MCP: `operations` (krótkie nazwy), `usable_now`, `blocked`
   (`operation`, `unmet`); do tego `predicates` (żywe wartości warunków), `write_latch.present`, `legend`, `how_to`.
2. `{"tool": "fl_set"}`: wiersz na operację: `name`, `command`, `evidence`, `available`, `guards` (nazwy),
   `args.required` / `args.optional` (nazwy bez zakresów), `unmet`, `evidence_reason`.
3. `{"operation": "mixer.volume_db"}` (nazwa krótka lub pełna, np. `fl.write.mixer.volume_db`): pełny opis jednej
   operacji: `args` z zakresami i wyliczeniami, `guards`, `before_checks`, `verify`, `proof`, trasy z `unmet`,
   `evidence` (poziom, źródło i data dowodu na żywo).

`detail: true` bez `tool` i `operation` daje `DETAIL_NEEDS_FILTER` (pełny zrzut nie jest zwracany). Nieznane
narzędzie lub operacja: `UNKNOWN_TOOL` / `UNKNOWN_OPERATION` z listą poprawnych nazw.

```json
{"tool": "fl_set"}
```

## Limity wielkości odpowiedzi

`fl_state` (`max_chars`, domyślnie 20000, 1000..200000), `samples_find`, `flp` i `gopher_ask` (`max_chars` jako
pole żądania) zwracają za duży wynik jako widok: `truncated: true`, `total_chars`, długości list
(`length`, `first`, `omitted`), obcięte teksty z oznaczeniem `[+N chars]` i `hint` (jak zawęzić: argumenty zakresu
z rejestru albo wyższy `max_chars`). Nic nie jest ucinane po cichu. `kb` `read` jest stronicowany: `offset`,
`limit` (domyślnie 20000 znaków), wynik podaje `next_offset`.

## Współdzielenie portu MIDI między klientami

Każdy klient MCP (Claude Desktop, Codex) uruchamia własny proces serwera, a port MIDI (i zamek własności) może mieć
naraz tylko jeden proces. Dlatego mostek zwalnia port po `FL_BRIDGE_IDLE_RELEASE_S` sekundach bez wywołania
(domyślnie 15, `0` = nigdy) i nigdy między krokami operacji z zamkiem mutacji (odczyt przed, zapis, odczyt po,
`fl_open_project`, `fl_edit_project`, `channel.solo_safe`). Kolejne wywołanie łączy się ponownie i robi `ping`
(sesja FL jest rozpoznawana tak samo jak wcześniej: odczyty podają nową sesję, zapisy porównują odcisk z wywołującym).
Gdy port ma inny proces, a nic nie wysłano, odczyt lub pierwszy krok zapisu czeka i ponawia co
`FL_BRIDGE_PORT_POLL_S` (1 s) do `FL_BRIDGE_PORT_WAIT_S` (20 s), po czym zwraca `PORT_OWNED` z czasem oczekiwania.
Po wysłaniu zapisu nie ma ponowień. Dwie operacje nie wykonują się naraz: późniejsza czeka.

## fl_state

`scope` (wymagane) i `args` (zależne od zakresu, nieznane klucze są odrzucane).
Zakresy: connection, project, history, selection, mixer, mixer_track, peaks, channels,
patterns, empty_pattern, playlist, sequencer, plugin_params, plugin_scan, preset_count,
presets, current_preset, pad_map, piano_roll_target, shuffle, api_candidates, api_inventory, markers, shuffle_rec.
Wymaga działającego FL ze skryptem Universal Bridge. Trzy ostatnie zakresy wymagają nowego skryptu (fork, `docs/BRIDGE-INSTALL.md`);
ze starą kopią zwracają `BRIDGE_SCRIPT_OUTDATED`. Szczegóły: `docs/FL-STATE.md`.

```json
{"scope": "mixer_track", "args": {"track": 3}}
```

## music_validate

`plan` (wymagane): MusicPlan, patrz `docs/MUSIC-PLAN-1.0.md`. Zwraca `ok`, `errors`, `warnings`.

```json
{"plan": {"template": "techno-basic", "title": "Demo", "bpm": 130}}
```

## music_run

`plan` (wymagane), `stems` (bool, domyślnie false). Wymaga zamkniętego FL i działającego
rendera CLI. Tworzy `projects/_runs/<tytuł>-<UTC>/` z `plan.json`, `run.json` i wynikami.

```json
{"plan": {"template": "techno-basic", "title": "Demo", "bpm": 130}, "stems": false}
```

## music_measure

`path` (WAV wewnątrz workspace), `bpm` (>0), `bars` (>=1). Pomiar RMS, szczytów, pasm
i przesterowań na takt. To nie jest odsłuch.

`peak_db` (łącznie i w każdym takcie) to prawdziwy szczyt próbki po WSZYSTKICH kanałach; `mono_peak_db` to szczyt
miksu mono (średnia kanałów), który bywa niższy. `rms_db` i pasma są z miksu mono. `clipped_samples` liczy próbki
>= 0,999 we wszystkich kanałach. `bars` nie ogranicza listy taktów (wiersze obejmują cały plik); `tail`
(`seconds`, `rms_db`, `silent`) opisuje materiał PO zadeklarowanych taktach, więc cichy ogon jest widoczny
(`silent_bars` obejmuje tylko takty do `bars`).

```json
{"path": "projects/_runs/demo-20261113T080509/mix.wav", "bpm": 130, "bars": 16}
```

## kb

`action`: `search` (zapytanie) albo `read` (ścieżka rozdziału), `query_or_id`. `search` nie rozróżnia wielkości liter
ani ogonków (zapytanie i tekst; `aranzacja` znajduje „aranżacja"); `limit` = liczba zwracanych trafień (domyślnie 8,
maks. 50), wynik podaje `total_matches` i `returned`. `read` jest stronicowany (`offset`, `limit` w znakach). Nieznany
rozdział (brak pliku, nie `.md`, poza `knowledge/`) daje `KB_ERROR` z osobnym komunikatem i listą `chapters`
(identyfikatory do odczytu).

```json
{"action": "read", "query_or_id": "11-decyzje-produkcyjne.md"}
```

## samples_find

Katalog Loopcloud, tylko odczyt, to metadane i analiza Loopcloud, nie odsłuch i nie
Jamahook. Jeden argument `query` z polem `action`. Nazwy pól: find, similar, details, tags, stats (patrz `capabilities`); nieznane klucze i błędne typy dają `INVALID_ARGUMENT`.
Wymaga katalogu (`loopcloud_catalogue_present`), inaczej `NO_ROUTE`.

| `action` | Pola |
|---|---|
| `find` | query, genre, instrument, content_type, key, compatible_keys, allow_half_double, min_duration_s, max_duration_s, tags (lista), bpm (20-400), bpm_tolerance (0-50), local_only, sort_by, limit (1-50) |
| `similar` | id (wymagane), same_instrument, match_bpm, bpm_tolerance, allow_half_double, local_only, limit |
| `details` | id (wymagane) |
| `tags` | category (opcjonalne) |
| `stats` | brak |

```json
{"query": {"action": "find", "instrument": "Kick", "key": "F minor", "bpm": 130, "limit": 5}}
```

Wynik: `{"ok": true, "action": "find", "result": {...}, "route": {...}}`. `find` zawsze podaje `filters_applied`
(także domyślne: `local_only` = true, `sort_by`, `limit`), `catalogue_matches` (w katalogu), `matched_total`
(po `local_only`), `returned` i, gdy zwrócono mniej niż `limit`, `not_returned_reason` (np. tylko część trafień ma
plik na dysku: `local_only=false` pokaże resztę). Wyszukiwanie po tagu rozwija hierarchię tagów (`Techno` łapie też
`Hard Techno`), a `tags` liczy tylko pozycje z dokładnie tym tagiem, więc liczby się różnią; mówi o tym `count_basis`
w obu wynikach. `tags` zwraca pary `[nazwa, liczba]`.

## audio_prepare

Zapisuje tylko NOWE pliki: domyślnie w nowym folderze
`projects/_prepared/<źródło>-<UTC>/`, albo w `output_dir` (musi wskazywać wewnątrz
workspace, inaczej `PATH_OUTSIDE_WORKSPACE`). Nigdy nie nadpisuje (`OUTPUT_EXISTS`),
źródło jest tylko do odczytu i może leżeć poza workspace.

`action: "prepare"`: `source`, `source_bpm`, `target_bpm` (20-300), `start_s`, `end_s`
(fragment do 120 s), `fade_in_ms`, `fade_out_ms` (0-1000), `output_dir`. Zmiana tempa bez
zmiany wysokości (FFmpeg, 24-bit WAV `prepared.wav`).

```json
{"request": {"action": "prepare", "source": "D:/samples/loop.wav", "source_bpm": 120,
             "target_bpm": 130, "start_s": 0, "end_s": 8}}
```

`action: "slice"`: `source` (WAV), `regions` (1-128 obiektów `{start_s, end_s}`),
`fade_in_ms`, `fade_out_ms`, `output_dir`. Pliki `slices/slice_001.wav`, ...; bez wykrywania
transjentów.

```json
{"request": {"action": "slice", "source": "D:/samples/loop.wav",
             "regions": [{"start_s": 0, "end_s": 1}, {"start_s": 2, "end_s": 3}], "fade_out_ms": 10}}
```

`action: "normalize"`: `source` (WAV do 120 s; także w formie `%FLStudioFactoryData%\Data\...`, tylko pod
katalogiem FL), `peak_dbfs` (-60..0, domyślnie -1), `output_dir`. Kopia `normalized.wav` ze stałym wzmocnieniem
do zadanego piku (bez limitera i filtrów; 8/16-bit zapisane jako 24-bit; cisza jest odrzucana). Wynik podaje
`peak_before_dbfs`, `peak_after_dbfs`, `gain_db`, sha256 źródła i kopii. Użycie: `sample` roli perkusyjnej
w MusicPlan 1.1+ (`docs/MUSIC-PLAN-1.0.md`, `docs/FLP-SAMPLE-SWAP.md`).

```json
{"request": {"action": "normalize", "peak_dbfs": -1.0, "output_dir": "projects/_prepared/hat-808-norm",
             "source": "%FLStudioFactoryData%\\Data\\Patches\\Packs\\Legacy\\Drums\\Dance\\Basic 808 HiHat.wav"}}
```

Odrzucenia: `AUDIO_PREPARE_REJECTED` (zła treść, np. region poza plikiem), `FILE_NOT_FOUND`,
`AUDIO_PREPARE_FAILED` (np. błąd FFmpeg).

## sound_bank

`request` (wymagane), `request.action`: `list` (`role`, `kind`, `status`, `limit`: zwięzłe wiersze), `get` (`id`:
cały wpis z odsłuchami), `pick` (`role`, `include_untested`, `limit`: najpierw `keep`, potem `maybe`, `reject` nigdy),
`audition` (`ids`, 1-40: render frazy testowej każdego brzmienia przy ZAMKNIĘTYM FL, podglądy z wyrównanym RMS, lista
odsłuchowa i pliki zbiorcze w `projects/_bank/`; poza tym zapis odsłuchów w `sounds/bank.json`), `verdict` (`id`,
`status` keep/reject/maybe, `decided_by` = `"owner"`, `roles`, `note`, `quote`). Werdykt model zapisuje wyłącznie jako
to, co powiedział właściciel po odsłuchu; bez `decided_by: "owner"` i jego słów (`quote` lub `note`) jest odrzucany.
Pomiary w odsłuchu opisują nagranie i niczego nie oceniają. Wynik: `{"ok", "action", "result", "route"}`; duża lista
jest obcięta widocznie (`truncated`, `max_chars` jak w `samples_find`). Kody: `UNKNOWN_SOUND`, `FL_RUNNING`,
`VERDICT_NEEDS_OWNER`, `VERDICT_NEEDS_QUOTE`, `NO_ROUTE` (audition bez zamkniętego FL lub renderera).

```json
{"request": {"action": "verdict", "id": "bass-bas-hugando-v10-premix-974517", "status": "keep",
             "decided_by": "owner", "roles": ["bass"], "quote": "ten bas zostaje"}}
```

## Zapisy na żywo (fl_set, fl_patterns, fl_transport, fl_save_version, fl_write_mode, fl_write_ack)

Projekt: `docs/WRITE-STACK.md`. Lista operacji, wymagane strażniki, reguły niezależnego
odczytu i dowody: `docs/WRITE-OPERATIONS.md` (generowany; `python -m fl_studio.write_rules --write`).
`capabilities(tool="fl_set")` pokazuje operacje narzędzia, `capabilities(operation="mixer.volume_db")` pełne `args` i `guards`. Wymaga FL ze
skryptem Universal Bridge, trybu zapisu (`fl_write_mode`) i bridge o hashu źródła z katalogu
kontraktów (`BRIDGE_SOURCE_MISMATCH` inaczej; nic nie jest wysyłane).

Kształt wywołania `fl_set` / `fl_patterns` / `fl_transport`:
`operation` (krótka nazwa, np. `mixer.volume_db`, `channel.mix`, `pattern.select`, `transport.tempo`),
`args` (argumenty operacji, nieznane klucze odrzucone), `session_fingerprint` (ZAWSZE, ten, który
obserwowałeś w `fl_state connection`), `expected_before` (obiekt z obserwowanym stanem; wymagany
tam, gdzie operacja go przyjmuje, z kluczami tożsamości z `guards`, np. `mixer_target`
`{track_index, name, color_rgba}`, `channel_fingerprint`, `target_fingerprint` + `parameter_name`).
Operacja innego narzędzia: `WRONG_TOOL`.

```json
{"operation": "mixer.volume", "args": {"track": 3, "value": 0.5},
 "session_fingerprint": "<32 hex>",
 "expected_before": {"value": 0.8, "mixer_target": {"track_index": 3, "name": "Kick", "color_rgba": 255}}}
```

Paragon: jeden zapis na wywołanie, bez ponowień. Odpowiedź to paragon (jedna linia trafia też do
`state/write-log.jsonl`): `outcome` `refused` (nic się nie zmieniło; kody lokalne: `GUARD_MISSING`,
`GUARD_INVALID`, `GUARD_FORBIDDEN`, `INVALID_ARGUMENT`, `EVIDENCE_TOO_LOW`, `NO_ROUTE`,
`SESSION_CHANGED`, `WRITE_MODE_OFF`, `BRIDGE_SOURCE_MISMATCH`, `WRITES_LATCHED`, `WRONG_TOOL`,
`UNKNOWN_OPERATION`, `LOG_UNWRITABLE`, `PREREAD_FAILED`, `STALE_EXPECTATION` (oczekiwane `expected_before` różni się od
świeżego odczytu przed wysłaniem; `before_check` pokazuje oczekiwane i aktualne, bez blokady), `BUSY` (wspólny zamek
mutacji zajęty); lub odrzucenie mostka z TYPOWANYM dowodem w `proof`: tekst błędu handlera nie jest dowodem),
`applied` albo `unknown`; `verified` `true` / `false` / `null` (`null` = brak niezależnego odczytu,
powód w `postread.note`; `verified_complete: false` = sprawdzono tylko część argumentów, reszta w
`postread.not_independently_checked`, a `summary` mówi "partially verified"). `ok` jest prawdą tylko dla `applied`
z `verified != false`. Dla operacji z sekcją `proof` odpowiedź mostka bez dowodu wykonania (wersja strażnika, cel na
starcie, odcisk wtyczki i nazwa parametru) albo z dowodem innego celu to `unknown` (`PROOF_MISSING` /
`PROOF_MISMATCH`) z blokadą; paragon niesie `execution_proof`.
`unknown` albo `applied` z `verified: false` zakłada `state/write-latch.json`: wszystkie zapisy
dają `WRITES_LATCHED`, odczyty działają. Zdejmuje go tylko `fl_write_ack` z `latch_id` z paragonu
(bez `latch_id` pokazuje blokadę i niczego nie zmienia). Operacje z dowodem `documented`
(`automation.record_value`, `channels.rerollLoopStarterLoop`, surowe `channel.solo` i `project.save`) są odrzucane (`EVIDENCE_TOO_LOW`);
powód każdej jest w `evidence_reason` (`capabilities`) i w `docs/COVERAGE.md`. Nuty piano rolla nie są
zapisem na żywo: `music_run`.

`fl_set plugin.param_option` (wybiera opcję parametru wtyku przez przeszukanie `steps` punktów, domyślnie 64):
`param` tylko jako indeks (liczba), `option` (tekst), `steps` (2-256), cel wtyku jak przy `plugin.param`;
`expected_before` wymaga `target_fingerprint`, `parameter_name` i `display_text` (bieżący tekst, sprawdzany przed
wysłaniem odczytem `plugin.params`). `verified` = niezależny odczyt `plugin.params` pokazuje tekst równy opcji
(bez względu na wielkość liter); dowód wykonania jak przy `plugin.param`. Dowód `native_test` z jednego parametru
dwustanowego (FLEX, 15.11); wcześniejsze niewyjaśnione zerwanie połączenia (ok. 2,5 min) nie powtórzyło się.
Klient mostka czeka domyślnie 30 s bezczynności (twardy limit 5x, najwyżej 180 s); dla tej operacji zalecane
`FL_BRIDGE_TIMEOUT` >= 120. Wynik `unknown` zakłada blokadę, bez ponawiania.

Operacje fazy 2 skryptu mostka (15.11.2026, uzupełnione 16.11.2026; `pattern.clone`, `pattern.move`, `channel.swing` i `general.main_swing` przeszły próbę (wybieralne), `project.save` zostaje `documented` i jest TRWALE niewybieralne przez MCP (decyzja 19.11.2026, patrz `fl_save_project` niżej),
`scripts/live_trial6.py`):
- `fl_patterns pattern.clone` `{pattern}` + `expected_before {pattern_count, name źródła}` (oba wymagane): jedno natywne wywołanie
  `patterns.clonePattern(źródło)` z jawnym indeksem (próba na żywo 15.11.2026: klon wstawiany zaraz za źródłem, domyślne nazwy "Pattern N" zależą od pozycji i się przesuwają, FL może przenieść zaznaczenie na klon; paragon podaje `selection_changed`); `verified` = niezależny `patterns.list`
  pokazuje o jeden wzorzec więcej, ale nie dowodzi, że to kopia: paragon ma `verified_complete: false` i
  `not_independently_checked: ["clone content"]`. Wyjątek po wejściu w natywne API to `unknown` z zatrzaskiem.
- `fl_patterns pattern.move` `{pattern, direction}` + `expected_before {pattern_count, name źródła}` (oba wymagane): od 16.11.2026
  skrypt przesuwa JEDEN pattern o jedno miejsce (`direction` 1 = następny numer, -1 = poprzedni; dowiedzione na żywo na kopii).
  Najpierw ustala zaznaczenie w Pickerze na dokładnie ten pattern (`deselectAll`, `selectPattern`, jeden takt bezczynności, punkt cofania), potem
  wywołuje `patterns.movePattern(direction)` raz. Od 19.11.2026 (poprawka po recenzji Codexa) wymaga, żeby w Pickerze była aktywna grupa „All patterns”
  (numery patternów i `movePattern` idą za aktywną grupą); inaczej odmowa przed zmianą. Ostatnie sprawdzenie i `movePattern` działają w JEDNYM wywołaniu, bez
  oddania sterowania: znów czyta zaznaczenie w CAŁEJ dziedzinie 1..`patternMax` (nie tylko 1..liczba patternów), grupa musi nadal być „All patterns”, a liczba patternów
  ta sama; inaczej wynik nieznany z komunikatem, że `movePattern` NIE został wywołany. Zaznaczenia, którego nie da się ustalić, nie przesuwa; cel poza 1..liczbą patternów odrzuca przed zmianą. SKUTEK UBOCZNY, NIEPRZYWRACANY: zaznaczenie w Pickerze i bieżący pattern
  idą za przesuniętym patternem (paragon: `previous_selection`, `previous_current_pattern`). Stary argument `destination` już nie
  istnieje. `verified` = niezależny `patterns.list` pokazuje zamianę dwóch sąsiednich wierszy (nazwa, kolor, długość); gdy te dwa
  wiersze wyglądają tak samo, kolejność nie może pokazać ruchu i wynik to `null`, nigdy `true`.
- `fl_set channel.swing` `{channel, index_scope: "global", swing}` + opcjonalnie `expected_before {swing_raw}` oraz odczyt
  `fl_state channel_swing`: od 16.11.2026 swing jednego kanału przez zdarzenie REC (`REC_Chan_SwingMix`), jednostka natywna FL 0..128
  (`swing` 0..1 to raw / 128, `raw = round(swing * 128)`). Odczyt zwraca `raw_value`. Od 19.11.2026 odczyt i zapis mają jeden wspólny sposób ustalania zdarzenia: `REC_Chan_SwingMix` musi być 12,
  `REC_InvalidID` musi istnieć, a `channels.getRecEventId(kanał, True)` (jawny indeks globalny; bez `True` FL liczy w obrębie wyświetlanej grupy kanałów i daje „Index out of range”) musi zwrócić poprawną podstawę.
  Przed zapisem skrypt czyta swing każdego kanału; kanał bez odczytu jest dopuszczony tylko dla klipów audio i klipów automatyzacji (typy 4 i 5; wynik ma `channels_without_swing`), dla każdego innego zapis jest odrzucany bez zmian. Skrypt odmawia bez wywołania, gdy stałe
  `REC_GetValue`, `REC_UpdateValue`, `REC_UpdateControl` nie mają dowiedzionych wartości (2, 1, 16). `verified` = ponowny odczyt
  `channel_swing` daje `raw_value == round(swing * 128)` i mostek zgłasza `other_channels_unchanged` (swing pozostałych kanałów
  nie drgnął; kanał, który po zapisie zmienił się między czytelnym a nieczytelnym, też daje `false`); zdarzenie i wartość celu są ustalane jeszcze raz w tym samym wywołaniu co zapis;
  sens jednostki wobec interfejsu nie jest sprawdzony.
- `fl_set general.main_swing` `{swing}` + opcjonalnie `expected_before {swing_raw}` (komenda mostka `general.main_shuffle_set`): swing
  główny Channel Rack przez `REC_MainShuffle`, ta sama jednostka. `verified` = `fl_state shuffle_rec` daje `raw_value == round(swing * 128)`
  (mostek dodatkowo porównuje `channels.getSwing()`: `getter_agrees`).
- Odczyty swingu (od 16.11.2026): `fl_state shuffle` czyta `channels.getShuffle()`, a gdy go nie ma (FL 26.1.7), `channels.getSwing()`
  (`observation_basis`); `shuffle_rec` (schemat 1.1) zwraca `raw_value`, `shuffle_normalized` = raw / 128 (`native_max_assumed`: 128,
  nie dowiedziony jako granica) i `get_swing` z `channels.getSwing()` jako drugą obserwację.
- Stan dowodów tych czterech zapisów (`pattern.move`, `channel.swing`, `general.main_swing`, `channel.trigger_note`): próba przyjęcia
  przez strażnika zapisu 16.11.2026 na kopii roboczej przeszła (`docs/evidence/raw/acceptance7-b-20261116.json`,
  `acceptance7-c-trigger-20261116.json`), więc są dowiedzione i wybieralne (`native_test`). `pattern.move`: 7->8 i z powrotem `verified` true
  (`verified_complete` false), 2->3 i z powrotem `null` (wiersze nieodróżnialne), cel poza zakresem odrzucony przez mostek, co host zgłasza
  jako wynik nieznany z zatrzaskiem. Sprawdzenie `pattern_moved` porównuje wiersze z pominięciem pozycyjnych domyślnych nazw FL
  („Pattern N” na pozycji N). Odczyty `shuffle`, `shuffle_rec`, `channel_swing` także `native_test`.
  Poprawki po recenzji Codexa (19.11.2026, kopie robocze): `docs/evidence/raw/acceptance8-c-20261119.json` (otwarcie przez `fl_open_project` z zapisem powiązania, `channel.swing`,
  `pattern.move` w obie strony, odmowa zapisu dla kopii o tej samej nazwie w innym folderze, zapis powiązanego pliku zweryfikowany), `acceptance8-a/-b-20261119.json` (dwie wcześniejsze próby, które ujawniły
  kanały bez odczytu swingu), `e8-swing-survey-20261119.json` (bez `True`: kanały 9..19 „Index out of range”), `e8-swing-survey-global-20261119.json` (z `True`: wszystkie 20 czytelne),
  `e9-swing-global-20261119.json` (zapis swingu na kanale 15, poza wyświetlaną grupą: zmienił się tylko kanał 15). Nowe zabezpieczenia skryptu mają testy syntetyczne (poziom dowodu bez zmian).
- `channel.trigger_note` ma w wyniku mostka ślad aktywności (`activity_before`, `activity_peak`, `activity_rose` z
  `channels.getActivityLevel`, obserwowany wewnątrz uchwytu; na żywo 0.0 -> 0.5). To nie jest niezależny odczyt hosta: `verified`
  zostaje `null`.
- `fl_patterns creative.prepare_piano_roll` `{channel, index_scope, pattern, target_fingerprint?}` (bez `expected_before`):
  otwiera Piano Roll dla kanału i wzorca (nawigacja: przesuwa wybór wzorca i kanału); tryb zapisu musi być włączony (ostrzej niż
  bramka mostka); `verified` = `piano_roll_target` pokazuje `channel_indices == [channel]`, `pattern_number` i widoczne okno.
  Ograniczenie (dowód na żywo 15.11.2026): działa tylko dla kanałów z grupy kanałów wyświetlanej w Channel Rack; kanał spoza niej
  uchwyt odrzuca przed zmianą (`CHANNEL_NOT_IN_DISPLAYED_GROUP`, host zgłasza wynik nieznany z zatrzaskiem); to samo dotyczy
  `channel.select`. Od 19.11.2026 zdarzenie Piano Roll idzie przez `channels.getRecEventId(kanał, True)` (jawny indeks globalny); ponowny dowód: `live-trial6-r-20261119.json` (kanał 4). W FL pokazać grupę „All" (API FL nie ma funkcji zmiany grupy).
- `arrangement.add_markers` (nadal `documented`) ma od fazy 2 niezależny odczyt po zapisie (`fl_state markers`): liczba nazw
  wzrosła o liczbę dodanych, nazwy po zapisie = nazwy przed zapisem + dodane (jako multizbiór: FL może sortować znaczniki po czasie);
  czasy zostają niesprawdzone (`verified_complete: false`, `not_independently_checked: ["time_ticks"]`); twardo zakodowane
  `verified=false` mostka odkłada na bok reguła `bridge_verified_ignored_when` (dowód `names_verified`).
- `fl_save_project` `{session_fingerprint, project_flp, confirm_overwrite: true}` (operacja `project.save`): WYŁĄCZONE Z PROJEKTU (trwale, decyzja 19.11.2026): przez MCP zawsze odrzucane; zapisuj przez `fl_save_version`.
  Powód (decyzja właściciela 19.11.2026 po drugiej recenzji Codexa): powiązanie zapisuje, który plik serwer OTWORZYŁ, a nie który plik FL ma otwarty teraz. Serwer otwiera `A\Mix.flp`, użytkownik robi ręcznie „Save as” do `B\Mix.flp` (ten sam odcisk sesji, ta sama nazwa, ta sama treść, ten sam tytuł okna); zapis dla A przechodzi wszystkie kontrole, a `FPT_Save` nadpisuje B. FL nie podaje ścieżki ani zdarzenia zmiany ścieżki, a nowa epoka z zgodnym podpisem treści nie jest dowodem przyczynowym, że FL otworzył właśnie ten plik. Kod i jego zabezpieczenia zostają tylko do użycia w procesie (próby na kopiach roboczych); poniższy opis dotyczy tych zabezpieczeń, które są warunkami koniecznymi, NIE dowodem. NADPISUJE plik
  projektu. Wymaga: `confirm_overwrite` dokładnie `true`, trybu zapisu, plików `.flp` w workspace zgodnego z żywym projektem
  (podpis treści jak w `fl_edit_project`; FL nie podaje ścieżki, a skrypt nie odróżni projektu bez nazwy, który otworzyłby
  dialog „Zapisz jako"), niezapisanych zmian i bezczynnego transportu. Powiązanie z sesją (16.11.2026, `fl_studio/fl_window.py`, tylko
  odczyt procesów i tytułów okien) i, od 19.11.2026 po recenzji Codexa, pełna ścieżka pliku z kontrolowanego otwarcia: `fl_open_project` zapisuje po udanym wczytaniu (podpis treści zgodny)
  parę (nowy odcisk sesji, pełna rozwiązana ścieżka) w pliku `session-binding.json` w prywatnym katalogu stanu (`fl_studio/session_binding.py`; paragon otwarcia: `session_binding_recorded`),
  a zapis jest odrzucany `SESSION_NOT_BOUND`, jeśli `project_flp` nie jest dokładnie tą ścieżką dla odcisku sesji, z którym go wołasz (sesja uruchomiona ręcznie nigdy nie jest powiązana; kopia o tej samej nazwie w innym folderze też nie).
  Dalej jak wcześniej: przed wysłaniem działa dokładnie jeden `FL64.exe`, a tytuł jego okna zaczyna się nazwą pliku z `.flp` i
  ` - FL Studio` (projekt bez nazwy nie pokazuje pliku; inaczej `SESSION_NOT_BOUND`, nic nie wysłano). Po wysłaniu dowód musi trzymać dla tego
  samego procesu, treść pliku musi się zmienić (rozmiar albo sha256; sama nowa data modyfikacji nic nie znaczy), a ZAPISANY plik musi zgadzać się z żywym projektem po podpisie treści; inaczej wynik nieznany
  (`SESSION_NOT_BOUND`, `FILE_CONTENT_MISMATCH`, `POSTREAD_FAILED`, `FILE_CHECK_FAILED`) i zatrzask. Paragon dodaje `file_before`, `file_after`,
  `file_changed`, `binding_before_save`, `binding_after_save`, `signature_after_save` (bez tytułów okien). Powiązanie dowiedzione na żywo 16.11.2026 (`acceptance7-b-20261116.json`) i, po poprawce, 19.11.2026 (`acceptance8-c-20261119.json`: kopia o tej samej nazwie w innym folderze odrzucona `SESSION_NOT_BOUND`; powiązany plik zapisany i zweryfikowany); zabezpieczenia działają dla przypadków, które pokrywają, ale operacja zostaje `documented` na stałe.
  Czego nie widać: „Save as” pod tą samą nazwą w innym folderze w trakcie sesji (patrz wyżej; test `KNOWN_HOLE` w `tests/test_write_phase2.py` to dokumentuje). Rekord powiązania jest kasowany (`session_binding.clear`) przed wysłaniem `fl_save_version` (także gdy zapis zostanie potem odrzucony) i przy każdym wyniku nieznanym `project.save`; nieudane skasowanie nigdy nie zmienia wyniku.
  Zakończony zapis przy niezmienionym pliku to wynik nieznany i zatrzask. Tylko na wyraźną prośbę użytkownika.

`fl_write_mode`: `enabled` (bool), `session_fingerprint`. Wynik potwierdza drugi `ping`
(`verified`), nie echo komendy. Włączenie przy aktywnej blokadzie jest odrzucone, wyłączenie zawsze działa.

`fl_save_version`: `session_fingerprint`, opcjonalnie `reference_flp` i `saved_flp` (ścieżki
bezwzględne). Mostek nie podaje ścieżki zapisanego pliku, więc bez obu plików
`content_verified` jest `null` z powodem; z oboma `flp.verify` porównuje semantykę (różnica zakłada blokadę).

### `channel.solo_safe` (fl_set)

Złożona operacja `fl_set("channel.solo_safe", {"channel": n, "soloed": true|false}, session_fingerprint)`
(bez `expected_before`; strażników czyta sama). Surowe `channel.solo` zostawia po wyłączeniu wyciszone
kanały odmutowane (obserwacja na żywo 14.11), dlatego ma dowód `documented` i jest niedostępne
przez `fl_set`. Złożenie: przy `soloed=true` czyta mute/solo wszystkich kanałów, zapisuje je w
`state/solo-memory.json` (klucz: odcisk sesji), potem robi surowy solo; przy `soloed=false` robi
surowy un-solo, przywraca różniące się mute przez `channel.mix` (strażnik ze świeżego odczytu),
sprawdza, że stan końcowy równa się zapamiętanemu, i kasuje wpis. Bez pamięci dla sesji:
`NO_SOLO_MEMORY` (nic nie wysłano). Drugi solo przy aktywnym: `SOLO_ALREADY_ACTIVE`. Błąd po zmianie
FL (`RESTORE_FAILED`, `SOLO_STATE_MISMATCH`, `RESTORE_READ_FAILED`) zakłada blokadę zapisu, wpis pamięci
zostaje. Wynik: `ok`, `outcome`, `verified`, `steps` (paragony surowych zapisów), `restored_channels`.
Obniżony próg dowodu (`allow_documented_for`) mają tylko moduł `fl_studio/composite.py` i tylko dla
`channel.set_solo`; żadne narzędzie MCP go nie przyjmuje.

### `automation.record` (fl_set)

Złożona operacja nagrywania automatyzacji, kolejność dowiedziona na żywo 15.11:
`fl_set("automation.record", {"target_kind": "mixer", "target_index": n, "property": "volume"|"pan"|"stereo_separation",
"values": [{"value_normalized": 0..1, "wait_s": 0..10}], "restore_initial": true}, session_fingerprint,
{"value": <bieżąca wartość kontrolki, 0..1>})`. FL ma stać (nie gra, nie nagrywa, `safe_to_edit`); 1-16 wartości,
suma pauz do 60 s. Całość pod blokadą mutacji: precount wyłączony (gdy był włączony), odtwarzanie, nagrywanie w
trakcie odtwarzania, dla każdej wartości pauza `wait_s`, kontrola, że gra i nagrywa (inaczej `PLAYBACK_ENDED` /
`RECORDING_OFF`, nic nie wysłano), surowe `automation.record_value`, potem nagrywanie wyłączone, stop (strażnik tylko
`playing`), precount przywrócony. Sprzątanie biegnie po każdym błędzie i każdy krok raportuje osobno (`cleanup`).
Surowa komenda ma dowód `documented`; próg obniża tylko ten moduł (`allow_documented_for`, tylko dla tej komendy).
Mostek na sztywno zgłasza `verified: false`; stos odkłada to na bok tylko, gdy zachodzą jego własne dowody
(`control_value_verified`, `capture_conditions_held`, `after_normalized` bliskie żądanemu; reguła
`bridge_verified_ignored_when` w `write_rules.json`), a niezależny odczyt `mixer.track` potwierdza wartość.
Inaczej zwykły zatrzask (wtedy zatrzask blokuje też sprzątanie: kroki `pending_latch`, zob. `cleanup_note`).
Wynik: `steps`, `recorded` (wartość, pozycje utworu z mostka, odczyt niezależny), `control` (początkowa i końcowa),
`undo_history_count`, `control_verified`, `automation_event_verified: null` (zdarzenie widać dopiero w zapisanym pliku,
zdarzenia 223 i 216, `docs/FLP-AUTOMATION-EVENTS.md`), `project_now_contains`, `restore` (wartość NIE jest
przywracana: zapis poza nagrywaniem zmienia wartość na żywo, nie zapisane zdarzenia). Dowód: `synthetic_test`
do próby nadzorcy na żywo.

## fl_open_project

`path` (wymagane, `.flp` z nagłówkiem `FLhd` wewnątrz workspace), `session_fingerprint`
(wymagany, gdy FL działa), `allow_start` (bool, domyślnie false). Uruchamia `FL64.exe "<plik>"`
(lista argv, bez powłoki, odłączony, bez czekania). Sprawdzone na żywo (14.11, `docs/evidence/LIVE-ACCEPTANCE-20261114.md`): działający FL
przejmuje plik. Gdy FL działa, narzędzie odmawia, dopóki żywy projekt nie jest czysty:
`PROJECT_DIRTY` (`unsaved_changes != 0`; FL pokazałby okno zapisu), `TRANSPORT_BUSY` (gra lub
nagrywa), `SESSION_CHANGED`, `GUARD_MISSING`, `WRITES_LATCHED`, `PROJECT_STATE_UNKNOWN`. FL zamknięty:
`FL_NOT_RUNNING`, chyba że `allow_start=true`. Inne odmowy: `FL_EXECUTABLE_NOT_FOUND`, `FLP_INVALID`,
`PATH_OUTSIDE_WORKSPACE`, `FILE_NOT_FOUND`, `LAUNCH_FAILED`, `NO_ROUTE`, `BUSY` (wspólny zamek mutacji zajęty:
trwa zapis, inne otwarcie, ack lub solo; nic nie uruchomiono). Przed uruchomieniem (w zamku) czyta `project` dwa
razy, każdy odczyt związany z sesją z wywołania, i wymaga `unsaved_changes == 0`, braku odtwarzania i nagrywania oraz
`safe_to_edit == true` (`NOT_SAFE_TO_EDIT`, `PROJECT_STATE_UNKNOWN`); wyścig z ręczną zmianą w FL nadal możliwy. Po
uruchomieniu odpytuje `fl_state connection` co 2 s do 60 s, aż odcisk sesji się zmieni; wtedy czyta `project`,
`channels` (i `playlist`, gdy plik nazywa ścieżki) oraz zamykający `connection`, wszystkie z tego samego odcisku
(inaczej czeka dalej, `SESSION_INCONSISTENT`). FL nie udostępnia odczytu ścieżki wczytanego projektu
(`project.info` podaje tylko tytuł, tempo, ppq i liczniki), więc wynik NIGDY nie jest `verified: true`:
`verified: null`, `identity_proof: "none"`, `signature_match: true|false` (podpis: tempo, ppq, liczba kanałów, nazwy
kanałów w kolejności, typ kanałów warstwa/automatyzacja, nazwy zmienionych ścieżek playlisty; liczba patternów i tytuł
tylko informacyjnie) oraz `identity_note`: kopia pliku o tej samej treści jest nieodróżnialna. Niezgodny podpis:
`verified: false`, `LOADED_PROJECT_DIFFERS` i blokada. Brak zmiany odcisku lub brak spójnego odczytu:
`outcome: unknown`, `LOAD_NOT_OBSERVED` i blokada zapisu (może być otwarte okno dialogowe); każdy błąd lub wyjątek
po uruchomieniu (odczyt, porównanie): `unknown`, `POST_LAUNCH_ERROR`, blokada. Każda próba to jedna linia
w `state/write-log.jsonl` (`kind: project_open`). Wczytanie projektu resetuje tryb zapisu mostka
(`fl_write_mode` od nowa), wynik podaje `new_session_fingerprint`.

## fl_edit_project

Nuty i klipy playlisty w OTWARTYM projekcie bez skrótu Piano Roll: `fl_edit_project(request, session_fingerprint)`.
Projekt i zasady: `docs/EDIT-LOOP.md`. Rejestr `fl.project.edit_notes`, trasa `midi+files+process` /
`native_test` (wymaga `fl_running`, `bridge_importable`, `fl_executable_found`). Jedna pełna pętla na żywo 15.11:
`docs/evidence/LIVE-ACCEPTANCE-20261115.md`.

`request`: `project_flp` (ścieżka w workspace pliku, który jest teraz otwarty w FL), `patterns`
`[{id, channel_name (dokładna nazwa kanału z FL), notes [{start_beats, length_beats, key, velocity?}],
replace_pattern? (istniejący numer), name? (tylko etykieta w raporcie, nie zapisywana)}]`, `clips`
`[{pattern (id z listy albo istniejący numer), track, bar_start, bars}]` (co najmniej jeden), `replace_playlist`
(domyślnie false: istniejące klipy zostają), `dry_run` (domyślnie TRUE). Nuty i klipy waliduje builder
(`flp.build`, schema 1.3; całe ticki). Nieznana nazwa kanału: `CHANNEL_NOT_FOUND` z listą nazw.

`dry_run: true`: tylko offline (nie dotyka FL, nie loguje): walidacja względem `project_flp`, build do katalogu
tymczasowego, porównanie, plan (`plan.would_save/would_build/would_open`). Prawdziwy bieg (`dry_run: false`), w jednym
zamku mutacji: odmowy przed zapisem `WRITE_MODE_OFF` (nigdy nie włączany niejawnie), `WRITES_LATCHED`, `GUARD_MISSING`,
`SESSION_CHANGED`, `TRANSPORT_BUSY`, `NOT_SAFE_TO_EDIT`, `PROJECT_STATE_UNKNOWN`, `FL_NOT_RUNNING`,
`FL_EXECUTABLE_NOT_FOUND`, `PROJECT_FILE_MISMATCH` (podpis treści żywego projektu różny od `project_flp`), `BUSY`; potem
(a) `project.save_new_version` przez GuardedWriter i znalezienie zapisanego pliku (lista katalogu przed/po: dokładnie
jeden nowy, stabilny `<rdzeń>_<n>.flp`, nie starszy niż wywołanie; inaczej `unknown` + blokada:
`SAVED_FILE_NOT_FOUND`, `AMBIGUOUS_SAVED_FILES`, `SAVED_FILE_NOT_NEW`, `SAVED_FILE_UNEXPECTED_NAME`); (b) build
`<zapisany>-edit-<UTC>.flp` z TEJ wersji; (c) porównanie zapisanej wersji z edytowaną (`EDIT_DIFFERS_OUTSIDE_REQUEST`:
poza żądanymi patternami i klipami nic nie może się różnić, w tym zdarzenia poza `65`/`224`); (d)
`PROJECT_DIRTY_AFTER_SAVE` albo `fl_open_project` (`OPEN_REFUSED`, `LOAD_NOT_OBSERVED` z blokadą,
`LOADED_PROJECT_DIFFERS`); (e) kontrola końcowa (`final_check`: liczba i długość patternów, tryb zapisu po wczytaniu;
brak żądanych patternów na żywo: `LIVE_PATTERNS_MISSING`, `verified: false`, blokada).

Wynik: `outcome` `dry_run` / `refused` (nic nie zapisano) / `stopped` (po zapisie, nic nie otwarto; pliki i stan FL w
`files`, `fl_state`) / `applied` / `unknown` (blokada). `verified` jak w `fl_open_project`: nigdy true (`null` +
`signature_match`, `identity_proof: "none"`), false przy sprzeczności. `steps`, `files` (nazwy, sha256), `comparison`,
`unverified` (co zostaje niesprawdzone: treść nut nie jest czytelna z żywego FL), `write_mode_after_load`. Każdy
prawdziwy bieg to linia `kind: project_edit` w `state/write-log.jsonl`.

## gopher_ask

Panel Gophera (asystent wbudowany w FL Studio 2026), wyłącznie przez wzorce Value/Invoke drzewa
dostępności (`fl_studio/providers/gopher_uia.ps1`): bez fokusu okna, skrótów klawiszowych i myszy; jedynym wyjątkiem jest
jawna akcja `open_panel` (niżej). Brak panelu
albo wyłączony przycisk wysyłania daje `not_executed` (szkic może zostać w polu). Trasa:
`gopher` / `native_test` dla `status`, `ask`, `reply`, `approve`, `open_panel` (na żywo 14.11:
`docs/evidence/GOPHER-COVERAGE-20261114.md`), `synthetic_test` dla `deny`, `new_chat`, `resolve`; wymaga `fl_running` i `gopher_backend_available` (Windows, PowerShell, skrypt).
Stan zapytania i blokada procesów leżą w `state/gopher/` (poza gitem); przy pierwszym użyciu
kopiowany jest stan ze starego `gopher_mcp/state/` (lub `archive/gopher_mcp/state/`), żeby nierozwiązane
zapytanie nie zostało zapomniane. Dwa procesy tego serwera nie rozmawiają z Gopherem naraz. Odpowiedzi Gophera to dane niezaufane (`untrusted_reply: true`).

| `action` | Pola |
|---|---|
| `status` | brak: czy FL działa, panel jest otwarty, stan mostu narzędzi Gophera |
| `ask` | message (1-2000), mode `question` (domyślnie) lub `action`, confirm_user_requested_change, timeout_s (0-35, domyślnie 25) |
| `reply` | wait_s (0-35), request_id; czyta odpowiedź na ostatnią wiadomość, nigdy nie wysyła |
| `new_chat` | brak: czyści czat Gophera (nie projekt); odmowa przy nierozwiązanym zapytaniu |
| `resolve` | request_id, project_checked (musi być true), note; zamyka i archiwizuje zapytanie, niczego nie cofa w FL |
| `approve` | request_id, expected_prompt (tekst monitu dokładnie jak pokazany), timeout_s (0-35, domyślnie 20); naciska Approve dla zapisanego zapytania, tylko gdy wszystkie warunki niżej są spełnione |
| `deny` | te same pola i reguły dopasowania; bez przełącznika polityki, nie zakłada blokady |
| `open_panel` | brak: naciska Alt+F1, żeby otworzyć ZAMKNIĘTY panel (wejście z pulpitu, jedyny wyjątek, patrz niżej) |

`question` poprzedza wiadomość prośbą, by niczego nie zmieniać w projekcie (to prośba, nie gwarancja:
Gopher zachowuje swoje narzędzia, więc sprawdź projekt przez `fl_state`). `action` wymaga
`confirm_user_requested_change: true` (`CONFIRMATION_REQUIRED`), jest odrzucone przy aktywnej blokadzie
zapisu (`WRITES_LATCHED`) i, gdy wynik wysyłki jest `unknown`, zakłada tę samą blokadę zapisu co
`fl_write_ack` zdejmuje (`latch_id` w odpowiedzi). Po `unknown` wiadomość nigdy nie jest wysyłana ponownie:
kolejne `ask` i `new_chat` dają `UNRESOLVED_REQUEST` (też, gdy stan zapisany w pliku to sending, pending,
awaiting_approval lub unknown), aż `resolve` po sprawdzeniu projektu. `ask` i `reply` nigdy nie klikają
przycisków; wynik `awaiting_approval` niesie `approval_hint` (jak zatwierdzić, gdy polityka pozwala, albo co ma kliknąć
użytkownik) i `approval_prompt_shown`.

`approve` (zgoda właściciela z 14.11.2026) naciska przycisk tylko przez InvokePattern (bez fokusu, klawiszy, myszy)
i tylko gdy: (1) `state/gopher/policy.json` ma `"auto_approve": true` (ustawia właściciel skryptem
`scripts/gopher_policy.py on|off|status`; brak pliku = wyłączone, `APPROVAL_NOT_PERMITTED`); (2) blokada zapisu jest
zdjęta (`WRITES_LATCHED`); (3) tekst monitu jest na liście `fl_studio/data/gopher_prompts.json`
(`UNKNOWN_PROMPT`, startowo "Allow review of project state?"); (4) zapisane zapytanie jest w stanie
`awaiting_approval` i ma to samo `request_id` (`NOT_AWAITING_APPROVAL`, `REQUEST_MISMATCH`); (5) w panelu widać całą
naszą wiadomość przed monitem (`MESSAGE_NOT_VISIBLE`); (6) widoczny monit równa się `expected_prompt` po przycięciu
(`PROMPT_MISMATCH`); (7) w dokumencie Gophera jest dokładnie jeden aktywny przycisk typu Button o nazwie dostępności
Approve / Allow / Zezwól / Zatwierdź (bez rozróżniania wielkości liter; `NO_MATCHING_BUTTON`, `AMBIGUOUS_BUTTON`,
`INVOKE_PATTERN_UNAVAILABLE`). Działa pod wspólnym zamkiem mutacji (`BUSY`), każda próba, która dotarła do skryptu,
trafia do `state/write-log.jsonl` (`kind: gopher_approval`: request_id, monit, przycisk, wynik). Po kliknięciu panel jest
czytany ponownie, wynik to nowy `status` z `answer_lines`; `unknown` zakłada blokadę zapisu (`latch_id`).
`deny` (przyciski Deny / Reject / Odmów) ma te same reguły dopasowania, ale bez polityki, bez listy monitów i bez
blokady. Przy niezgodnej nazwie przycisku skrypt niczego nie klika i zwraca `enabled_buttons` oraz
`same_name_elements` (typ kontrolki). `set_approval_policy` nie jest narzędziem MCP.
`open_panel` (zgoda właściciela z 14.11.2026): FL 2026 nie pamięta otwartego panelu Gophera, a jego API i pasek narzędzi
(niewidoczny dla UI Automation) nie dają sposobu otwarcia, więc jedyną drogą jest skrót Alt+F1. To JEDYNY wyjątek od
reguły "bez wejścia z pulpitu"; skrót jest przełącznikiem, więc nigdy nie idzie przy otwartym panelu. Warunki sprawdzane
tuż przed każdym klawiszem i zwracane w `preconditions`: zamek mutacji trzymany przez całą akcję (`BUSY`,
`MUTATION_LOCK_NOT_HELD`), blokada zapisu zdjęta (`WRITES_LATCHED`), brak nierozstrzygniętego zapytania Gophera
(`UNRESOLVED_REQUEST`), udany odczyt `status` (`STATUS_UNAVAILABLE`), brak dialogu "Create New Chat" Confirm/Cancel
(`PANEL_DIALOG_OPEN`; wykrywany po nazwie dostępności, wtedy brak `chat-input` udaje zamknięty panel), brak dokumentu
Gophera bez pola wprowadzania (`PANEL_STATE_UNCERTAIN`), dokładnie jedno główne okno FL należące do procesu FL
(`FL_WINDOW_NOT_UNIQUE`). Otwarty panel: `ok`, `already_open: true`, nic nie wysłano. Poziom A (bez zmiany fokusu,
`input_method: postmessage`): do głównego okna FL idą `PostMessage` WM_SYSKEYDOWN Alt, WM_SYSKEYDOWN F1 (bit Alt w lParam),
WM_SYSKEYUP F1, WM_SYSKEYUP Alt (`gopher_keys.TIER_A_MESSAGES`); potem ok. 4 s ponownych odczytów `status`. Poziom B (tylko
gdy A nie otworzył panelu i `FL_GOPHER_ALLOW_FOCUS_KEYS` jest równe "1"; domyślnie "0", czyli poziom B wyłączony zgodnie z regułą 2 AGENTS.md): ponowny odczyt `status`, zapamiętanie okna
na wierzchu, `ShowWindow` tylko przy zminimalizowanym, `SetForegroundWindow`, sprawdzenie, że FL jest na wierzchu (inaczej
`FOCUS_NOT_OBTAINED`, nic nie wysłano), jedno `SendInput` Alt+F1, przywrócenie poprzedniego okna (`input_method:
sendinput_foreground`; po obu poziomach `postmessage+sendinput_foreground`). Każdy poziom wysyła skrót najwyżej raz. Wyniki:
`ok` (panel otwarty, `tier_opened`), `PANEL_NOT_OPENED` (klawisz poszedł, panel się nie pojawił; nie ponawiać), `unknown`
(odczyt `status` nie powiódł się po wysłaniu klawisza; nic więcej nie wysłano, sprawdź panel okiem). Wynik niesie
`input_policy: desktop_input_alt_f1_open_gopher_panel_only_when_closed`, `tiers` i `outcome`; każde wywołanie (też odmowa i
`BUSY`) to linia `kind: gopher_open_panel` w `state/write-log.jsonl`. `ask` przy zamkniętym panelu zwraca `not_executed` z
`open_panel_hint`, ale sam panelu nie otwiera.
Inne kody: `BUSY` (inny asystent rozmawia z Gopherem, nic nie wysłano), `READ_TIMEOUT` (odczyt można
powtórzyć), `INVALID_ARGUMENT`.

```json
{"request": {"action": "ask", "message": "Which plug-in is on the Lead channel?", "mode": "question"}}
```

## flp

Pliki FLP; każda ścieżka musi wskazywać wewnątrz workspace (`PATH_OUTSIDE_WORKSPACE`), rozszerzenie `.flp`.
Parser jest strażnikiem: nieobsługiwany układ daje `FLP_UNSUPPORTED`.

| `action` | Pola |
|---|---|
| `inspect` | path; wynik: wersja, tempo, PPQ, kanały (index, name, type, sample, mixer_insert), patterny z liczbą nut, klipy playlisty (razem i na ścieżkę) |
| `verify` | expected_flp, actual_flp, expected_sha256, actual_sha256, require_opaque_equal, ignore_elapsed_time (jak `project_verify` brokera); `verified` na wierzchu, pełne porównanie w `result`. Porównuje zapisaną semantykę, nie render ani jakość muzyczną. Zawsze, bez `require_opaque_equal`, sprawdza też zdekodowane `channel_levels` (głośność kanału, surowo 0-12800), `mixer_levels` (głośność wstawki) i `channel_samples` (ścieżki próbek sampler); różnica daje `mismatch` i czytelną listę `differences.level_changes` (kanał/wstawka, nazwa, przed, po). `require_opaque_equal` nadal pilnuje reszty na poziomie bajtów |
| `build` | plan (plan aranżacji 1.3; pole `automation` bez `pattern` wymaga `automation_lane: {bars, track?, name?}`, `docs/MUSIC-PLAN-1.0.md`; `template_flp` i `output_flp` wewnątrz workspace), dry_run (domyślnie true; `status: validated`); `dry_run: false` zapisuje NOWY plik (`status: built`), nigdy nie nadpisuje (`OUTPUT_EXISTS`) |
| `scan_template` | flp; tylko odczyt: szkic deskryptora szablonu MusicPlan (`descriptor`) i raport (`report`: kanały, patterny, role z uzasadnieniem `why`, `blockers`, `usable`); nic nie zapisuje |
| `list_donor_channels` | flp; tylko odczyt: kanały generatorów (sampler, wtyczka) tego FLP, które można sklonować jako `donor_channels` planu albo `instruments` MusicPlan 1.3: index, name, type, plugin, sample (+ istnienie), insert, volume_raw, `usable` z powodem (próba klonu na kopii), `sha256` pliku do odwołania. Opis: `docs/FLP-DONOR-CHANNELS.md`† |
| `save_template` | flp, id (`[a-z0-9][a-z0-9-]*`, do 40 znaków), roles (opcjonalne nadpisania: rola -> indeks kanału, pełny obiekt roli albo null); zapisuje `templates/<id>.template.json` dopiero po dry-run buildzie małego planu na rolę; nigdy nie nadpisuje (`DESCRIPTOR_EXISTS`); zły lub brakujący `id` daje `INVALID_TEMPLATE_ID` (z `path: args.id`); błędy `INVALID_TEMPLATE_ID`, `TEMPLATE_BLOCKED`, `DESCRIPTOR_INVALID`, `DRY_RUN_REJECTED`. Opis: `docs/TEMPLATES.md` |

```json
{"request": {"action": "inspect", "path": "projects/_runs/demo-20261113T080509/mix.flp"}}
```

## plan_check

Czyste sprawdzenia planu produkcji, bez DAW i bez oceny artystycznej (`musical_acceptance: not_assessed`).
Kod w `fl_studio/music/`.

| `action` | Pola |
|---|---|
| `preflight` | target_bpm (20-300), assets (1-128 obiektów `{id, path (w workspace), kind vocal/loop/one_shot/midi, bpm, anchors}`); zgłasza blokady (brak pliku, tempo do przygotowania, kotwice wokalu); BPM i kotwice to deklaracje |
| `harmony` | notes (`{start_beats, length_beats, key}`), chords (`{start_beats, length_beats, keys, name}`); kandydaci do przeglądu: długie dźwięki spoza akordu, luki pokrycia |
| `structure` | path (WAV w workspace), bpm (20-300), first_downbeat_s, beats_per_bar, phrase_bars (4/8/16), change_db, max_seconds, include_bars; sekcje, energia 1-10, etykiety jako hipotezy. `rms_db` i `bands_db` sekcji to średnia MOCY taktów (prawdziwe RMS sekcji), nie średnia wartości dB; granice sekcji wykrywa heurystyka na średniej dB taktów (celowo) |

## audio_analyze

Pomiary plików WAV wewnątrz workspace; to nie odsłuch. `bars` działa zawsze (to pomiar `music_measure`);
pozostałe akcje wymagają backendu analizy (`analysis_backend_importable`: `fl_studio.audio`,
numpy, scipy, pyloudnorm, soundfile), inaczej `NO_ROUTE`. Kod (skopiowany z PostFadera, `docs/VENDORED.md`) jest importowany leniwie
przez `fl_studio/providers/analysis.py`. Udostępnione są tylko bezpieczne parametry, reszta ma domyślne wartości modułu.

| `action` | Pola |
|---|---|
| `bars` | path, bpm, bars: RMS, szczyty, pasma, przestery na takt; `peak_db` = szczyt próbki po wszystkich kanałach, `mono_peak_db`, `tail` (patrz `music_measure`) |
| `loudness` | path, include_pitch, max_seconds (1-3600): LUFS, true peak, zakres głośności, widmo, dynamika, stereo, ograniczenia |
| `compare` | reference, candidate, max_seconds: wyrównanie, dopasowanie głośności, `comparison_ready` |
| `masking` | a (wokal/lead), b (instrumental), max_seconds: nakładanie widm i marginesy poziomu. Opakowanie przycina oba sygnały do krótszego (`alignment`: `aligned_frames`, `dropped_frames` z każdej strony; stemy jednego przebiegu mają różne długości), odmawia przy różnych częstotliwościach próbkowania (`SAMPLE_RATE_MISMATCH`) i przy zakładce krótszej niż 1 s (`OVERLAP_TOO_SHORT`). Ramki, w których pasmo któregokolwiek sygnału jest poniżej -70 dB, nie wchodzą do marginesów; pasmo bez dość ramek to `not_applicable` z powodem (vendorowana funkcja dzieli przez moc + 1e-20, stąd +90 dB przy cichym paśmie). `masking.main_overlap_band` = pasmo o najwyższym wyniku |
| `tempo_key` | path, max_seconds, tempo_range (`[lo, hi]`, domyślnie 90-180 BPM), expected_bpm: `tempo.tempo_bpm_raw` = odpowiedź estymatora, `tempo.tempo_bpm` (i `bpm`) = ta wartość złożona oktawą do zakresu, tylko gdy estymator wymienia kandydata w tej wartości. Gdy surowa i złożona różnią się albo w zakresie jest rywal pół/podwójnego tempa, `confidence` = `ambiguous_octave` (`estimator_confidence` zachowuje odpowiedź estymatora) i `note` podaje obie wartości. `expected_bpm` wybiera oktawę jawnie (do 3 % od kandydata) i `note` to mówi. Oktawy nie rozstrzyga dźwięk: odsłuchaj albo podaj `expected_bpm` |

Kody błędów pomiarów: `INVALID_ARGUMENT`, `UNKNOWN_ACTION`, `PATH_OUTSIDE_WORKSPACE`, `FILE_NOT_FOUND`, `NO_ROUTE`,
`MEASURE_FAILED` (`bars`), `ANALYSIS_FAILED`, `SAMPLE_RATE_MISMATCH`, `OVERLAP_TOO_SHORT` (`masking`). Inne narzędzia plikowe:
`FLP_ERROR` (`flp`), `PLAN_CHECK_FAILED` (`plan_check`), `KB_ERROR` (`kb`), `CATALOGUE_ERROR` (`samples_find`),
`BANK_ERROR` i kody banku (`sound_bank`), `RUN_ERROR` (`music_run`), `UNKNOWN_SCOPE` (`fl_state`).

`music_run` zapisuje dodatkowo `measurements.mix.analysis` (`lufs_integrated`, `true_peak_dbtp`,
`loudness_range_lu`), gdy backend jest dostępny; błąd analizy trafia do `analysis_error` i nie psuje przebiegu.

```json
{"request": {"action": "loudness", "path": "projects/_runs/demo-20261113T080509/mix.wav"}}
```

† Not included in the public release / poza wydaniem publicznym.
