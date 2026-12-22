# Szablony MusicPlan z własnych projektów

Potok muzyczny (`MusicPlan` -> FLP -> WAV) nie jest związany z jednym szablonem. Dowolny zapisany FLP można zamienić
na deskryptor szablonu: plik `templates/<id>.template.json` w katalogu głównym workspace. Deskryptory z `templates/`
są szukane PRZED pakietowymi z `fl_studio/templates/` (np. `rhythm-techno-v4`). Plan wskazuje szablon polem
`"template": "<id>"` (`id`: `[a-z0-9][a-z0-9-]*`).

## Jak zrobić szablon ze swojego projektu

1. Zapisz projekt w FL (FL zamknięty lub projekt zapisany; narzędzie czyta tylko plik) i połóż go w workspace.
2. Wywołaj `flp` z akcją `scan_template` (nic nie zapisuje):
   `{"request": {"action": "scan_template", "flp": "projects/moj/projekt.flp"}}`.
   Wynik: `descriptor` (szkic) i `report`. Raport mówi, DLACZEGO każda rola, rodzaj (`kind`), slot patternu,
   ścieżka playlisty i insert zostały dobrane (`report.roles.<rola>.why`), co pominięto (`not_proposed`) oraz
   `blockers`. `report.usable` jest `true`, gdy nie ma blokady na poziomie pliku i jest co najmniej jedna rola.
3. Popraw, jeśli trzeba, nadpisaniami ról: `"roles": {"stabs": 4}` (rola `stabs` = kanał 4), `{"lead": null}`
   (usuń rolę), albo pełny obiekt roli (zostaje bez zmian i jest walidowany).
4. Zapisz: `{"request": {"action": "save_template", "flp": "...", "id": "moj-szablon", "roles": {...}}}`.
   Deskryptor powstaje dopiero po udanym dry-run: dla każdej roli budowany jest przez prawdziwy builder
   (`fl_studio.flp.build`, `dry_run`) mały plan jednego taktu, potem wszystkie role razem. Nic nie jest zapisywane
   do FLP; błąd = `DRY_RUN_REJECTED` i brak pliku. Istniejącego deskryptora (także pakietowego) nigdy nie
   nadpisuje (`DESCRIPTOR_EXISTS`); inny `id`, jeśli chcesz nową wersję.
5. Użyj w planie `"template": "moj-szablon"`; `music_validate` i `pipeline` znajdą deskryptor same.

## Co wykrywa skan

- Kanały generatorów (sampler, plugin): nazwa, typ, nazwa wtyczki (zdarzenie 201), sample (maskowany: ścieżki spoza
  workspace i FL jako `<path>\plik.wav`) wraz z kontrolą istnienia, insert miksera i jego nazwa, surowa głośność.
- Role: z nazwy kanału, potem nazwy sampla, nazwy patternu, nazwy ścieżki playlisty, na której leży pattern tylko tego
  kanału (kick, clap, snare, hat, perc, bass, lead, pad, stabs, arp, fx; nieznane = slug nazwy kanału).
  `kind`: sampler z rolą perkusyjną = `drum` (`key` 60), reszta `pitched` (bas 28..60, pozostałe 48..96).
  Zakres jest zachowawczy; gdy istniejące nuty wychodzą poza niego, raport ostrzega (rozszerz własnym obiektem roli).
- Kanały bez nut, gdy plik ma gdzieś nuty, i powtórzenie rodziny roli: pomijane (`not_proposed`); powtórzenie
  z nutami dostaje przyrostek `-2`.
- `pattern_slot`: najniższy pattern z jednym blokiem partytury, w którym grają nuty tylko tego kanału. Brak takiego =
  `null`: pierwsza partia tej roli staje się zwykłym NOWYM patternem (numerowanym po najwyższym patternie szablonu),
  bez schematu 1.2; kolejne partie tej roli wymagają, jak zawsze, schematu 1.2.
- `track`: kolejne wolne, włączone ścieżki playlisty od 1 (ścieżki z kilkoma etykietami są pomijane).

## Blokady (czego builder nie przyjmie)

Poziom pliku (cały szablon odpada): `NO_PLAYLIST_CLIP` (playlista bez żadnego klipu), `TEMPO_AUTOMATION`,
`PLAYLIST_UNSUPPORTED` (wersja FL spoza zwalidowanych profili), `TEMPO_MISSING`, `METER_NOT_WHOLE_TICKS`,
`NO_GENERATOR_CHANNELS`, `NO_TRACK_RECORDS`. Poziom kanału (odpada rola tego kanału):
`DUPLICATE_CHANNEL_NAME` (builder szuka kanału po nazwie, nazwa musi być unikalna w całym pliku; osobny insert nie
pomaga), `EMPTY_CHANNEL_NAME`, `SAMPLE_MISSING` (sampler bez pliku na tym komputerze, render byłby cichy).
Za mało wolnych ścieżek playlisty to `problems` raportu i odmowa przy zapisie.

## Granice

- To szkic z heurystyk, nie odsłuch: nazwa kanału nie dowodzi brzmienia presetu, zakresy nut to ostrożne
  przybliżenie. Dry-run dowodzi tylko, że builder przyjmie plan, nie że efekt brzmi dobrze.
- Role perkusyjne to samplery (jedna nuta, wymiana sampla działa); wtyczki są zawsze `pitched`.
- Szablon jest przypięty do sha256 pliku: po ponownym zapisaniu projektu w FL deskryptor przestaje pasować
  (`TEMPLATE_HASH_MISMATCH`); zrób nowy skan i nowy `id`.
- Plik FLP musi leżeć w workspace. Chronione projekty nie są zmieniane: skan i dry-run tylko czytają.
- Wyniki skanu projektów z `projects/`: `docs/TEMPLATE-SCAN-RESULTS.md`†.

† Not included in the public release / poza wydaniem publicznym.
