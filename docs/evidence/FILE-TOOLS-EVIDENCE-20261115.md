# Dowody użycia narzędzi plikowych (15.11.2026)

Claude Code (podagent), 15.11.2026. Cel: wynik prawdziwego użycia operacji, które dotąd miały tylko testy na atrapach.
FL Studio był ZAMKNIĘTY przez cały czas; żadnego renderu, bez `fl_state`, `fl_set`, `fl_patterns`, `fl_transport`,
`fl_save_version`, `fl_open_project`, `fl_edit_project`, `gopher_ask`, `music_run`. Bez commita. Surowe wyniki
(przycięte, bez nazw plików i ścieżek z katalogu próbek): `docs/evidence/raw/file-tools-20261115.json`.

## Jak wywoływano

- **MCP** = prawdziwy serwer `fl-studio` (uruchomiony przed najnowszym kodem). Działały: `capabilities`, `music_validate`,
  `music_measure`, `kb`, `samples_find`, `audio_prepare`, `audio_analyze`, `flp`, `plan_check`.
- **in-process** (`.venv`, `from fl_studio import tools`) tam, gdzie serwer nie ma narzędzia (`sound_bank`: brak w
  działającym serwerze) albo wejście jest zbyt duże do wklejenia w wywołanie MCP (trzy plany m1 i plan m2 v2, pełny plan
  aranżacji 13 kB), a także do odczytu pełnych wierszy `samples_find` (prywatność) i dodatkowych prób odmów.
- Niezależna kontrola: własny kod Pythona (numpy, soundfile, pyloudnorm, scipy; własny minimalny parser zdarzeń FLP,
  który korzysta wyłącznie z tabeli rozmiarów zdarzeń projektu, więc kontrola parsera nie jest w pełni niezależna na poziomie
  ramkowania, tylko na poziomie interpretacji pól).

## Tabela

| Operacja | Wywołanie | Wejście | Niezależna kontrola | Werdykt | Uwagi |
|---|---|---|---|---|---|
| music.validate | MCP (mały zepsuty plan) + in-process (4 plany, zepsuta kopia) | m1 `music-plan.json` (1.0), `-donor` (1.3), `-hatswap` (1.1), m2 `music-plan-v2.json` (1.2); zepsuta kopia: nuta 0,3 beat, rola `nosuchrole`, tonika `H`, klucz 200, bpm 5 | własne sprawdzenie klas wysokości: tylko G# (56) w basie na 15,75 beat jest poza A moll, to `notes[47]` (ostatnia z 48) | correct | 4 plany ok (m1: 1 ostrzeżenie `OUT_OF_SCALE`, m2: 0); zepsute: `OFF_GRID`, `UNKNOWN_ROLE`, `OUT_OF_RANGE`, `INVALID_VALUE` (tonika), `BPM_MISMATCH`, `SECTION_NO_PART`, `DRUM_KEY_MISMATCH`, `EMPTY_NOTES`, `UNKNOWN_FIELD`, `MISSING_FIELD`, `PART_NO_SECTION`; brak szablonu: `TEMPLATE_MISSING` |
| music.measure | MCP | `p6-donor` mix.wav, 136 BPM, 8 taktów | czas 18,0101 s, peak/RMS z miksu mono (średnia kanałów), RMS taktów 1-8, sha256 zgodne | partly | patrz błąd 2; odmowa `PATH_OUTSIDE_WORKSPACE` ok |
| audio.bars | MCP | ten sam plik | wynik identyczny z music.measure | partly | jak wyżej |
| audio.loudness | MCP | `p2` mix.wav | pyloudnorm: -14,0509 LUFS; peak próbki -2,0113 dBFS; true peak 4x -1,985; RMS -15,064; korelacja 0,9453 | correct | odmowa spoza workspace: `PATH_OUTSIDE_WORKSPACE` |
| audio.compare | MCP | `p2` vs `p3-levels` mix | LUFS -14,05 / -17,22 (zgodne), dopasowanie +3,171 dB, szczyt po dopasowaniu +0,58 dB (z -2,59), 23 próbki clip | correct | `comparison_ready: false` (pewność dopasowania niska, długości 15,496 vs 15,432 s) - uczciwy wynik |
| audio.masking | MCP | `p3-levels` kick vs bass; `p6-donor` clap vs snare2 | LUFS clap -26,387 / snare2 -22,438 (zgodne z wynikiem) | partly | patrz błędy 3 i 4 |
| audio.tempo_key | MCP + in-process | miksy m1 p2, p3, p5, p6 (136 BPM, A moll) oraz m2 p2 | prawda: 136 BPM, A moll | **wrong** (tempo) / correct (tonacja) | m1: 68,0 BPM z pewnością `high`, 135,999 tylko jako kandydat `double_time`; tonacja A moll (m1 `high`/`medium`); m2 p2: 135,999 poprawnie, ale pewność tonacji `low`. Patrz błąd 1 |
| audio.slice | MCP | `p2` mix, region 1-5 s, fade_out 10 ms, `projects/_prepared/_evidence/src-slice` | 176400 ramek równe `mix[44100:220500]`, różnica 0 przed fade, ogon równy liniowemu fade (3,7e-9) | correct | odmowy: istniejący katalog `OUTPUT_EXISTS`, katalog poza workspace `PATH_OUTSIDE_WORKSPACE` |
| audio.normalize | MCP | slice -> `_evidence/norm`, peak -3,0 dBFS | peak przed -3,0498, po -3,0000, wzmocnienie 0,0498 dB (wynik: 0,05) | correct | |
| audio.prepare | MCP | slice 136 -> 128 BPM, 0-4 s, fade 5/20 ms | 187425 ramek = 4,25 s (oczekiwane 4 * 136/128), PCM_24, profil klas wysokości podobny (wysokość zachowana), pierwsze próbki wyciszone, ostatnia 0 | correct | wynik `verification: file_and_duration` |
| samples.stats | MCP | `stats` | 66 plików audio w korzeniach (własne `find`: 66) | correct | 5628 pozycji, 2843 z BPM, 5099 z analizą, 50 lokalnie |
| samples.tags | MCP + in-process | bez kategorii i `Genres` | wartości kategorii: lista par `[nazwa, liczba]` (nie obiekty), 67 pozycji, `Techno` = 2596 | correct | brak w dokumentacji kształtu wiersza |
| samples.find | MCP + in-process | `tags: ["Techno"]`, limit 50; odmowy | patrz błąd 5 | partly | odmowy `INVALID_ARGUMENT` (limit 500, nieznany klucz, bpm 1000); nieznany tag daje `ok` z 0 wyników; pola wiersza w raw JSON |
| samples.similar | MCP + in-process | id z `find`, limit 3/10 | seed nie występuje w wynikach; dodatkowe pole `distance`; `returned` <= `candidates_compared` | correct | nieznany id -> `INVALID_ARGUMENT` |
| samples.details | MCP + in-process | id z `find` | `id` zgodny; pola jak w wierszu `find` + `catalogue_folder`, `file_size_bytes` | correct | nieznany lub brak id -> `INVALID_ARGUMENT` |
| kb.search | MCP + in-process | `sidechain`, `aranżacja`, `aranzacja` | grep: `sidechain` w 9 plikach, wynik 5 plików / 8 trafień | partly | patrz błąd 6 |
| kb.read | MCP + in-process | `04-aranzacja.md`, offset 0 limit 3000, offset 3000 limit 5000 | `total_chars` 5234 = długość pliku; strona 1 `truncated: true`, `next_offset: 3000`; strona 2 `truncated: false`; sklejenie stron = plik | correct | odmowy: nieistniejący, przeniesiony (`10-fl-studio-mcp.md` jest w `archive/knowledge`), `../AGENTS.md`: `KB_ERROR`; offset za końcem daje `ok` z pustą treścią |
| flp.inspect | MCP | szablon (`v4-hook-fixed`) | własny parser: tempo 136, PPQ 96, 18 kanałów (nazwy, typy, wstawki zgodne), patterny 16/8/48/48/48/16/64/4/40 nut, 202 klipy, rozkład na ścieżki 36/28/36/28/22/42/10 | correct | odmowa pliku spoza workspace `PATH_OUTSIDE_WORKSPACE` |
| flp.verify | MCP | p2 vs p2; p2 vs p3-levels (domyślnie i z `require_opaque_equal`) | własny diff zdarzeń: dokładnie dwa rekordy zdarzenia 219 różne (poziom 10000 -> 12800 i -> 3000) | partly | p2 vs p2: `matched`; p2 vs p3: patrz błąd 7 |
| flp.build | MCP (plan tylko roli kick) + in-process (cały plan m1) | plan aranżacji z planu m1 (`to_arrangement_plan`) | ponowny odczyt: kick 4 nuty na 0/96/192/288 ticków, długość 24, klawisz 60, kanał 15, 1 klip (0, 1536); pełny plan: liczby nut patternów i 11 klipów zgodne z planem | correct | odmowa istniejącego pliku `OUTPUT_EXISTS`; pełny build m1 daje plik BAJT W BAJT równy `projects/m1-eight-bars/p2/mix.flp`† (sha256 d41d744c...529a); prędkość zapisana jako 107 dla 106 (skala FL 0..128) |
| flp.scan_template | MCP + in-process | szablon v4 i `FutureRave v11` | liczby kanałów/patternów/klipów zgodne z własnym parserem | correct | v11: 9 ról, brak blokad; v4: blokada `EMPTY_CHANNEL_NAME` (kanał 16) |
| flp.list_donor_channels | MCP | `FutureRave v11` | własny parser: te same 10 generatorów, te same indeksy i flagi zdarzenia 0 | correct | kanał 17 `PLK Nasim` FLEX `usable: true`; kanał 14 `BAS Hugando`: `CLONE_REFUSED` (zdarzenie 0 = 00) |
| flp.save_template | MCP | kopia szablonu w `_evidence`, id `evidence-test-20261115` | plik istnieje i ładuje się jako JSON; `music_validate` z tym szablonem daje ok | correct | patrz plik na końcu; odmowy: ten sam id `DESCRIPTOR_EXISTS`, zły id `INVALID_ARGUMENT` (patrz błąd 9), plik spoza workspace `PATH_OUTSIDE_WORKSPACE` |
| plan.preflight | MCP | 4 zasoby (w tym brakujący, w tym 128 BPM przy celu 136) | `duration_ratio` 128/136 = 0,941 | correct | `TEMPO_PREPARATION_REQUIRED`, `ASSET_MISSING`; zasób spoza workspace: `PATH_OUTSIDE_WORKSPACE` |
| plan.harmony | MCP | A (57), G# (56) 2 beaty nad Am, krótkie D 0,25 beat nad F | ręcznie: 2,25 z 8,25 beatów poza akordem = 0,2727 | correct | oznaczony tylko G# (56); krótka nuta pominięta |
| plan.structure | MCP | m2 p2 mix (32 takty, 136 BPM); m1 p6 mix | 56,475 s = 32 takty; 4 sekcje 8+8+8+8 | partly | patrz błąd 8 |
| bank.list / get / pick | in-process (serwer bez `sound_bank`) | 17 wpisów: 11 `keep`, 6 `reject` | bezpośredni odczyt `sounds/bank.json`: te same statusy; `pick bass` = 4 zachowane, `pick lead` = 0 (także z `include_untested`), odrzucone nigdy nie zwracane | correct | `get` zwraca `{entry}`; nieznany id: `UNKNOWN_SOUND` |
| bank.verdict (tylko odmowy) | in-process | brak `decided_by`, `decided_by: "model"`, owner bez cytatu (na fikcyjnym id), nieznany id | `sounds/bank.json` bez zmian (md5 przed i po) | correct | patrz błąd 9 (kody) |
| bank.audition | pominięto | | | n/d | wymaga FL zamkniętego i renderera, czyli zapisu odsłuchów; poza zakresem tej próby |

## Znalezione błędy i niezgodności

1. **audio.tempo_key: tempo połowiczne z pewnością `high`.** Wejście: miksy m1 (p2, p3-levels, p5-hatswap, p6-donor),
   136 BPM, A moll. Oczekiwane: 136. Faktyczne: `bpm: 68.0`, `confidence: high` (0,93), `half_time: 34`, `double_time:
   135.999`; prawdziwe tempo jest tylko jako kandydat. Dla m2 p2 wynik jest poprawny (135,999), ale `confidence` tonacji `low`.
   Skutek: samo pole `bpm` nie wolno brać za tempo; trzeba czytać kandydatów. Ocena: błąd estymacji (znany typ), nie
   awaria. Tonacja A moll poprawna na wszystkich czterech.
2. **music.measure / audio.bars: `peak_db` liczony z miksu mono (średnia L i R).** Wejście: `p6-donor` mix.wav. Oczekiwane
   (peak próbki): -0,36 dBFS; faktyczne `peak_db: -1.1`. Wartości taktów (`peak_db`, `rms_db`) też z mono (zgodne z własnym
   miksem mono co do 0,1 dB). `clipped_samples` liczy wszystkie kanały, więc nie jest zaniżone. Dokumentacja (`TOOLS.md`)
   nie mówi, że to peak miksu mono. Dodatkowo `bars: 8` nie ogranicza wyniku: zwrócono 11 taktów (całe 18 s), `silent_bars`
   obejmuje tylko takty do 8, więc cichy ogon (-82 i -102 dB) nie jest zgłoszony.
3. **audio.masking: stemy z jednego przebiegu mają różne długości.** Wejście: `p3-levels` stem-kick (622994 ramek) vs
   stem-bass (683185). Faktyczne: `ok: true`, `context_ready: false`, powód "source frame counts differ" i BRAK pól
   `masking`/`balance`. Wszystkie stemy m1 mają różne długości (14,12 do 15,49 s), więc masking na prawdziwych stemach
   nie zadziała bez przycięcia; narzędzie nie przycina i nie wskazuje, jak to naprawić.
4. **audio.masking: absurdalne wartości dB.** Wejście: `p6-donor` clap vs snare2 (równe długości). Faktyczne:
   `vocal_minus_instrument_active_median_db: 90.19`, p90 do 172 dB, przy różnicy LUFS -3,95 LU. Dla stemów perkusyjnych z
   ciszą cyfrową różnice względem podłogi STFT nie mają sensu; `possible_masking_index` 0,0684 jest przez to niepewny.
5. **samples.find: liczba trafień tagu większa niż liczba z `tags`.** Wejście: `tags: ["Techno"]`. `tags(Genres)` podaje 2596,
   `find` podaje `catalogue_matches: 2630`; z 43 zwróconych wierszy tylko 36 ma `Techno` w `tags`/`genres` (reszta pasuje przez
   rozwinięty łańcuch tagów/folderów). Dodatkowo `local_only` domyślnie `true`: `limit: 50` zwraca 43 (nie 50), co dokumentacja
   (`TOOLS.md`) nie mówi. `samples.tags` zwraca pary `[nazwa, liczba]`, nie obiekty.
6. **kb.search: ciche ucinanie do 8 trafień i brak odporności na brak ogonków.** Wejście: `sidechain`. Faktyczne: 8
   wyników z 5 plików; grep znajduje termin w 9 plikach (m.in. 20, 21, 22, README, nieobecne). Narzędzie MCP `kb` nie ma
   argumentu limitu wyszukiwania (limit dotyczy tylko `read`) i nie sygnalizuje ucięcia. `aranzacja` (bez ogonka) nie znajduje
   rozdziału `04-aranzacja.md` po nagłówku. Komunikaty błędu `read` i uwaga wyniku odsyłają do nieistniejących `kb_list` /
   `kb_read`; wszystkie trzy przypadki odmowy (brak pliku, przeniesiony, `../`) mają identyczny komunikat.
7. **flp.verify: zmiana poziomów kanałów nie jest raportowana jako różnica domyślnie.** Wejście: `p2/mix.flp` vs
   `p3-levels/mix.flp`. Oczekiwane: różnice w kategorii poziomów. Faktyczne (domyślnie): `status: matched`, `verified: true`,
   `changed_patterns: []`; jedyny ślad to `opaque_preservation.changed_event_ids: ["219"]` z `included_in_verified: false`.
   Dopiero `require_opaque_equal: true` daje `mismatch`. Własny diff potwierdza, że różnią się dokładnie dwa rekordy 219.
   Domyślny `verified: true` jest więc zbyt łagodny dla zmian poziomów (`not_compared` wymienia faderów miksera, ale nie
   poziomy kanałów).
8. **plan.structure: `rms_db` sekcji to średnia z wartości dB taktów, nie RMS sekcji.** Wejście: m2 p2 mix. Sekcje: -23,5 /
   -17,6 / -15,8 / -20,6 dB; RMS mocy sekcji: -22,7 / -17,4 / -15,8 / -18,3. Dla m1 p6 sekcja taktów 9-10 ma `rms_db: -60,2`
   (średnia -41,3 i -79,2), a RMS mocy to -44,3 dB. Pole zaniża poziom sekcji o nierównych taktach (do 16 dB); `energy_1_10`
   pochodzi z tej wartości. Poprawnie: 32 takty zliczone, `bars_analysed` pomija niepełny ostatni takt (m1 p6: 10, a `bars` miało 11).
9. **Niezgodności kodów z dokumentacją.** `flp.save_template` ze złym id: faktycznie `INVALID_ARGUMENT` (strażnik
   argumentów), dokumentacja `TOOLS.md` mówi `INVALID_TEMPLATE_ID`. `sound_bank verdict` bez `decided_by`: faktycznie
   `INVALID_ARGUMENT`, dokumentacja mówi `VERDICT_NEEDS_OWNER`. `plan.preflight` wskazuje narzędzie `local/audio_prepare`
   (stara nazwa). `music_validate` z brakującym szablonem wypisuje bezwzględną ścieżkę w komunikacie.

Obserwacje bez oceny błędu: `capabilities` z `fl_open_project` jako `usable_now: 1` przy zamkniętym FL (zależy od
`allow_start`); `samples.find` rzędy mają `swing` i `rhythmic_density` równe 0,0 dla wszystkich widzianych pozycji (pola analizy
prawdopodobnie niewypełniane); `flp.build` podaje inny `plan_sha256` dla `dry_run` true i false.

## Które operacje zasługują na `native_test`

Warunek: wywołane przez prawdziwy serwer MCP i potwierdzone niezależnie. (Nie zmieniano rejestru ani
`native_evidence.json`; to decyzja nadzorcy.)

**Zasługują** (MCP + niezależna kontrola zgodna): `music.validate` (zepsuty plan; poprawne plany tylko in-process, ale ta
sama funkcja), `audio.loudness`, `audio.compare`, `audio.slice`, `audio.normalize`, `audio.prepare`, `samples.stats`,
`samples.similar`, `samples.details`, `kb.read`, `flp.inspect`, `flp.build` (dry run i prawdziwy zapis przez MCP, plik
sprawdzony ponownie), `flp.list_donor_channels`, `flp.save_template`, `flp.scan_template`, `plan.preflight`,
`plan.harmony`. Uwaga: `samples.tags` zasługuje po opisaniu kształtu wiersza.

**Nie zasługują jeszcze:**
- `audio.tempo_key`: tempo błędne w 4 z 5 plików (błąd 1); można nadać po poprawieniu wyniku lub oznaczeniu pewności.
- `audio.masking`: dla prawdziwych stemów nie daje wyniku (błąd 3), a wartości dB bez sensu (błąd 4).
- `music.measure`, `audio.bars`: poprawne tylko dla miksu mono; wymaga doprecyzowania peaku/ogona (błąd 2).
- `flp.verify`: domyślne `verified: true` przy zmienionych poziomach (błąd 7).
- `plan.structure`: błędny `rms_db` sekcji (błąd 8).
- `samples.find`: niezgodność liczności tagu i domyślne `local_only` (błąd 5).
- `kb.search`: ciche ucięcie do 8 trafień (błąd 6).
- `bank.list`, `bank.get`, `bank.pick`, `bank.verdict`: sprawdzone tylko in-process, serwer działający nie ma `sound_bank`;
  po restarcie serwera powtórzyć przez MCP. `bank.audition`: niesprawdzone.

## Pliki zapisane

- `docs/evidence/FILE-TOOLS-EVIDENCE-20261115.md` (ten plik), `docs/evidence/raw/file-tools-20261115.json`.
- `projects/_prepared/_evidence/`: `src-slice/slices/slice_001.wav`, `norm/normalized.wav`, `prep/prepared.wav`,
  `m1-kick.flp`, `m1-full.flp`, `evidence-template-copy.flp` (kopia szablonu).
- **Deskryptor szablonu (do decyzji nadzorcy, NIE usunięty):** `templates/evidence-test-20261115.template.json`
  (katalog `templates/` w głównym katalogu repo powstał przy tym zapisie; pakietowe szablony leżą w `fl_studio/templates/`).
  Wskazuje `projects/_prepared/_evidence/evidence-template-copy.flp`†, sha256 `af7737c2...`, 7 ról.

## Re-check po poprawkach (15.11.2026)

Claude Code (podagent), po commicie "Fix eight defects found by real use of the file and analysis tools". FL Studio był
ZAMKNIĘTY; jedyne uruchomienie FL to render z wiersza poleceń, który wykonuje kod banku (`bank.audition`, jeden dźwięk,
jeden render). Bez MIDI, bez wejścia z pulpitu, bez `fl_state`/`fl_set`/Gophera. Skrypt: `scripts/file_tools_recheck.py
<out.json>` (powtarzalny; za każdym razem nowy folder `projects/_prepared/_recheck-<znacznik>/`, nic nie nadpisuje, ale
każde uruchomienie wykonuje też jeden render `bank.audition`, chyba że podano `--no-audition`).
Surowy wynik (ścieżki względem repo, bez nazw użytkownika): `docs/evidence/raw/file-tools-recheck-20261115.json`†
(pola `summary`, `defects`, `operations[*].checks` z oczekiwaną i faktyczną wartością).

Różnica wobec pierwszej próby: wywołania idą przez funkcje, których używają narzędzia MCP (`fl_studio.tools`:
`music_validate`, `music_measure`, `kb`, `samples_find`, `audio_prepare`, `audio_analyze`, `flp`, `plan_check`,
`sound_bank`), nie przez działający serwer (ten ładuje nowy kod dopiero po restarcie klienta). Każde sprawdzenie ma
wartość, której zła implementacja nie spełni: własne obliczenie (soundfile, numpy, pyloudnorm, własny odczyt plików),
stała przypięta przez niezależne kontrole z pierwszej próby (tabela wyżej) albo niezmiennik. Znaczenie `native_test` dla
tych 31 operacji: **użyte naprawdę na prawdziwych danych workspace i zgodne z niezależnym obliczeniem lub wartością
przypiętą; nie dotyczy żywego FL i nie jest odsłuchem.** Wynik: 31 z 31 operacji przeszło, wszystkie poprawki potwierdzone.

### Poprawione błędy (numery z pierwszej próby)

| Błąd | Wejście | Wartość przed poprawką | Wartość teraz | Wynik |
|---|---|---|---|---|
| 1 tempo, oktawa | miksy m1 p2, p3-levels, p5-hatswap, p6-donor; m2 p2 | `bpm` 68,0, `confidence: high` | `tempo_bpm` 135,999, `confidence: ambiguous_octave` (surowe 68,0 w `tempo_bpm_raw`); `expected_bpm` 136 daje 135,999, `expected_bpm` 68 daje 68 (`octave_source: expected_bpm`); tonacja A moll we wszystkich pięciu | zgodne |
| 2 szczyt w stereo | m1 p6-donor mix | `peak_db` -1,1 (miks mono) | `peak_db` -0,4 (własny szczyt próbki po obu kanałach -0,36), `mono_peak_db` -1,1, ogon 3,892 s, -45,5 dB; `audio.bars` identyczne | zgodne |
| 3 i 4 masking | p3-levels kick vs bass (622994 vs 683185 ramek); p6-donor clap vs snare2 | `context_ready: false` bez pól; mediana +90,19 dB | wyrównanie: 622994 ramek, 0 i 60191 odrzuconych; mediana +4,82 dB, p90 najwyżej 24,36 dB; LUFS -26,39 / -22,44, różnica -3,95 LU; `OVERLAP_TOO_SHORT` i `SAMPLE_RATE_MISMATCH` na syntetycznych parach | zgodne |
| 5 Loopcloud, liczności | `tags: ["Techno"]` | 2630 vs 2596 bez wyjaśnienia; 43 z limitu 50 bez słowa | `filters_applied.local_only: true`, `count_basis`, `matched_total` 43 = `returned` 43, `not_returned_reason`; 43 z 43 zwróconych plików istnieje na dysku; `local_only: false` zwraca 50; 2630 >= 2596 | zgodne |
| 6 kb search | `sidechain`, `aranzacja` / `aranżacja` | 8 trafień bez informacji o reszcie; brak `04-aranzacja.md` bez ogonków | `total_matches` 13 = `returned` przy limicie 50, pliki wyniku = pliki z własnego skanu `knowledge/`; domyślnie 8 z 13 i uwaga o reszcie; te same trafienia z ogonkami i bez; trzy osobne komunikaty odmowy bez `kb_list`/`kb_read` | zgodne |
| 7 flp.verify, poziomy | m1 p2 vs p3-levels | `matched`, `verified: true` | `mismatch`, `verified: false`, `level_changes.channel_levels`: dokładnie (10000 -> 12800) i (10000 -> 3000); p2 vs p2 `matched` bez zmian poziomów | zgodne |
| 8 plan.structure, RMS sekcji | m2 p2 (32 takty), m1 p6 (10 taktów) | -23,5 / -17,6 / -15,8 / -20,6; sekcja 9-10: -60,2 | -22,7 / -17,4 / -15,8 / -18,3 (własna średnia mocy taktów zgodna co do 0,15 dB, także m1: -14,3 i -44,3 dB) | zgodne |
| 9 kody błędów | `save_template` ze złym, za długim i brakującym id; `verdict` bez `decided_by` i z `decided_by: model`; `plan.preflight`; `music_validate` bez szablonu | `INVALID_ARGUMENT`; `local/audio_prepare`; bezwzględna ścieżka w komunikacie | `INVALID_TEMPLATE_ID` (trzy przypadki), `VERDICT_NEEDS_OWNER` (dwa), `tool: audio_prepare`, `TEMPLATE_MISSING` bez ścieżki | zgodne |

### Wynik per operacja (31)

| Operacja | Wejście | Sprawdzony fakt | Wynik |
|---|---|---|---|
| music.validate | m1 `music-plan.json`, m2 `music-plan-v2.json`, zepsuta kopia, plan z nieistniejącym szablonem | 1 ostrzeżenie `OUT_OF_SCALE` na `parts[3].notes[47]` = jedyna nuta poza A moll z własnego sprawdzenia klas wysokości; m2 0 ostrzeżeń; zepsuta kopia: `OFF_GRID`, `UNKNOWN_ROLE`, `INVALID_VALUE`, `BPM_MISMATCH`; brak szablonu: `TEMPLATE_MISSING` bez ścieżki | przeszło |
| music.measure | m1 p6-donor mix, 136 BPM, 8 taktów | szczyt po obu kanałach, szczyt mono, czas 18,01 s, ogon 3,892 s i jego RMS, RMS taktu 1, sha256 pliku; `PATH_OUTSIDE_WORKSPACE` | przeszło |
| audio.bars | ten sam plik | szczyt po obu kanałach, wynik identyczny z `music.measure`, `silent_bars` tylko do zadeklarowanych taktów, `tail` | przeszło |
| audio.loudness | m1 p2 mix | LUFS -14,05, szczyt próbki -2,01, RMS -15,06, korelacja 0,9453 (pyloudnorm, numpy); true peak w 0,5 dB od szczytu próbki | przeszło |
| audio.compare | m1 p2 vs p3-levels mix | LUFS -14,05 / -17,22, wzmocnienie +3,171 dB, szczyt po wzmocnieniu +0,58 dB, 23 próbki >= 0,999, `comparison_ready: false` (niska pewność wyrównania) | przeszło |
| audio.masking | p3-levels kick vs bass, p6-donor clap vs snare2, pary syntetyczne | patrz błędy 3 i 4 | przeszło |
| audio.tempo_key | pięć miksów, `expected_bpm` 136 i 68, `tempo_range` [100, 150] | patrz błąd 1; zły zakres daje `INVALID_ARGUMENT` | przeszło |
| audio.slice | m1 p2 mix, 1,0-5,0 s, fade 10 ms | 176400 ramek, próbki równe źródłu (różnica 0), ostatnie 10 ms = źródło razy liniowy zanik; `OUTPUT_EXISTS`, `PATH_OUTSIDE_WORKSPACE` | przeszło |
| audio.normalize | wycinek -> -3,0 dBFS | szczyt po -3,00 (własny odczyt), wzmocnienie 0,05 dB = -3,0 minus szczyt przed, kształt fali = źródło razy stała | przeszło |
| audio.prepare | wycinek 136 -> 128 BPM, 0-4 s, fade 5/20 ms | 4,25 s (4 x 136/128), początek wyciszony, koniec 0, profil klas wysokości bliższy źródłu niż zwykłe przepróbkowanie (wysokość zachowana) | przeszło |
| samples.find | `tags: ["Techno"]`, limit 50, odmowy | patrz błąd 5; odmowy: limit 500, nieznany klucz, bpm 1000 = `INVALID_ARGUMENT`; nieznany tag: `ok`, 0 wyników | przeszło |
| samples.similar | id z `find`, limit 5 | seed nie występuje w wynikach, wyniki posortowane rosnąco po `distance`, `returned` <= `candidates_compared`; nieznany id `INVALID_ARGUMENT` | przeszło |
| samples.details | id z `find` | `id` zgodny, wszystkie pola wiersza `find` obecne i równe; nieznany id `INVALID_ARGUMENT` | przeszło |
| samples.tags | kategoria `Genres` | pary `[nazwa, liczba]`, 67 wartości, `Techno` 2596, malejąco, `count_basis` | przeszło |
| samples.stats | bez argumentów | `audio_files_in_roots` 66 = własny rekurencyjny licznik plików audio w korzeniach, 5628 plików w katalogu | przeszło |
| kb.search | `sidechain`, `aranzacja`, `aranżacja` | patrz błąd 6; limit 51 daje `KB_ERROR` | przeszło |
| kb.read | `04-aranzacja.md` stronami 0/3000 i 3000/5000 | `total_chars` 5234 = długość pliku, `next_offset` 3000, strony sklejone = plik; odmowy (przeniesiony, brak, `../`) `KB_ERROR`; offset za końcem: `ok`, pusto | przeszło |
| flp.inspect | szablon v4 (`hook-fixed`) | tempo 136, PPQ 96, 18 kanałów, patterny 16/8/48/48/48/16/64/4/40 nut, 202 klipy, rozkład 36/28/36/28/22/42/10 (wartości z własnego parsera z pierwszej próby), rozmiar pliku; `PATH_OUTSIDE_WORKSPACE` | przeszło |
| flp.verify | m1 p2 vs p2, vs p3-levels (domyślnie i `require_opaque_equal`) | patrz błąd 7 | przeszło |
| flp.build | pełny plan m1 (`to_arrangement_plan`), plan tylko dla kick | dry run nic nie zapisuje; build daje plik bajt w bajt równy `projects/m1-eight-bars/p2/mix.flp`† (sha256 d41d744c...529a), 11 klipów; drugi build `OUTPUT_EXISTS` bez zmiany pliku; kick: 2 klipy = ceil(8 / 4), nuty w pliku | przeszło |
| flp.scan_template | szablon v4, FutureRave v11 | v4: 7 ról i blokada `EMPTY_CHANNEL_NAME`; v11: 9 ról, brak blokad, 19 kanałów / 11 patternów / 203 klipy = własny parser; sha256 deskryptora = sha256 pliku | przeszło |
| flp.list_donor_channels | FutureRave v11 | 10 generatorów, kanał 17 FLEX `usable`, kanał 14 `CLONE_REFUSED`, sha256 pliku | przeszło |
| flp.save_template | kopia szablonu v4 w folderze próby, id `recheck-<znacznik>` | deskryptor w `templates/` ładuje się, wskazuje kopię i jej sha256, `music_validate` z nim przechodzi; `DESCRIPTOR_EXISTS`, `INVALID_TEMPLATE_ID` x3, `PATH_OUTSIDE_WORKSPACE` | przeszło |
| plan.preflight | zasób 128 BPM przy celu 136, brakujący plik, zasób poza workspace | `ASSET_MISSING` i `TEMPO_PREPARATION_REQUIRED`, `duration_ratio` 0,9412 = 128/136, `tool: audio_prepare`; zgodny zasób: `technical_preflight_passed`; `PATH_OUTSIDE_WORKSPACE` | przeszło |
| plan.harmony | A, G# (2 beaty) nad Am, F, krótkie D (0,25) nad F | 2,25 z 8,25 beata poza akordem = 0,2727 (ręcznie), kandydat tylko G# (56), czyste nuty: 0 | przeszło |
| plan.structure | m2 p2, m1 p6-donor | patrz błąd 8; 32 takty = 4 x 8, m1: 10 taktów (`bars_analysed` pomija niepełny takt) | przeszło |
| bank.list | `sounds/bank.json` | 17 wpisów, 11 `keep`, 4 z rolą bass, kolejność i limit = własny odczyt pliku | przeszło |
| bank.get | pierwszy wpis | wpis równy wpisowi z pliku; nieznany id `UNKNOWN_SOUND` | przeszło |
| bank.pick | bass, lead, hat | zachowane dźwięki roli = własny filtr pliku (bass 4, lead 0, hat 1); odrzucone nigdy nie wracają | przeszło |
| bank.verdict | KOPIA banku w folderze próby (narzędzie przyjmuje katalog główny) | odmowy `VERDICT_NEEDS_OWNER` (brak i `model`), `VERDICT_NEEDS_QUOTE`, `UNKNOWN_SOUND`; werdykt przyjęty tylko na kopii (poprzedni w `history`); sha256 `sounds/bank.json` przed i po jednakowy | przeszło |
| bank.audition | KOPIA banku, `kick-basic-808-kick-1ae716` (próbka fabryczna), jeden render FL z wiersza poleceń | audycja `ok`, fraza `kick-4x4-2bar`, długość 7,063 s, zapisane `peak_db` -1,94 i `rms_db` -16,12 równe własnemu odczytowi miksu, `wav_sha256` = sha256 miksu, podgląd istnieje; sha256 prawdziwego banku bez zmian | przeszło |

### Uwagi

- `bank.verdict` i `bank.audition` zapisały tylko w kopii banku (`projects/_prepared/_recheck-<znacznik>/bank-root/`):
  werdykt kopii to dane próbne ("scratch-copy fixture", nie werdykt właściciela). Prawdziwy `sounds/bank.json` ma ten sam
  sha256 przed i po. Kopia szablonu FLP dla renderu leży w tym samym folderze.
- Sprawdzenie "poziom podglądu około -20 dB RMS" w `bank.audition` było nieskuteczne: podgląd jest MP3 i odczyt nie dał
  wartości (`actual: null`, przeszło z założenia); nie liczy się jako dowód. Poziom RMS i szczyt są sprawdzone na miksie.
- Zapisane przez próbę: `projects/_prepared/_recheck-20261115T134615/` (wycinek, normalizacja, przygotowany plik, dwa
  pliki FLP z buildu, kopia szablonu, kilka krótkich WAV do odmów masking, kopia banku z jednym renderem) i deskryptor
  `templates/recheck-20261115t134615.template.json` (katalog `templates/` jest w `.gitignore`; do decyzji nadzorcy).
  Trzy wcześniejsze przebiegi z budowy skryptu (bez ukończonego renderu) zostały usunięte razem z ich deskryptorami.
- Nie znaleziono nowych błędów produktu; kilka początkowych niepowodzeń skryptu było pomyłkami skryptu (limit `max_chars`
  obcina wynik `find` z 50 wierszami, krotki zamiast list, położenie pól w wyniku `compare`).
- `fl.state.shuffle` zostaje `synthetic_test` (potrzebuje żywego FL).

† Not included in the public release / poza wydaniem publicznym.
