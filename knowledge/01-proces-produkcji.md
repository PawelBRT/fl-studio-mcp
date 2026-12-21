# Proces produkcji od pomysłu do mastera

Kolejność etapów i to, które narzędzie MCP obsługuje każdy z nich. Każdy etap kończy się **bramką**: jeśli nie jest spełniona, nie przechodzisz dalej.

## 0. Brief (przed czymkolwiek)
Ustal z właścicielem w jednym akapicie:
- gatunek i referencje (1–3 utwory);
- BPM i tonację (albo materiał źródłowy);
- długość i przeznaczenie (YouTube/streaming czy klub/DJ);
- co ma zostać z materiału źródłowego, a co ma być nowe.

Przy remiksie zmień co najmniej dwa wymiary: perkusję i bas, tempo, harmonię, paletę brzmień albo strukturę.

**Bramka:** brief zapisany w notatce projektu.

## 1. Analiza referencji i źródła
- `postfader/audio_estimate_tempo_and_key` daje BPM i tonację. Potwierdź je słuchem.
- `local/analyze_structure` daje sekcje, energię na takt i pasma w czasie.
- `postfader/audio_analyze_file` daje LUFS, true peak, pasma widma, stereo i dynamikę.
- `postfader/audio_transcribe_melody` daje szkic melodii (zawsze sprawdź wynik).

**Bramka:** mapa sekcji referencji (`09-analiza-referencji.md`) i docelowe liczby (LUFS, balans pasm).

## 2. Kompozycja (rdzeń, 8–16 taktów)
- Progresja (`02-harmonia.md`), potem bas, który z niej wynika (`03-melodia-bas-groove.md`), potem hook lub motyw.
- Narzędzia PostFadera: `compose_chord_progression`, `compose_bassline`, `compose_melody`, `compose_drums`. To szkice, które zawsze poprawiasz pod brief i styl właściciela.
- Zapis nut na żywo: `piano_roll_write_notes` (wymaga aktywacji mostka Piano Roll), perkusja `fl_set_step_sequence`.
- Zapis nut w pliku (offline): `arrangement_build` 1.2, `new_patterns` z nutami albo z pliku .mid. Pattern gra kanał generatora z szablonu.

**Bramka:** pętla 8 taktów brzmi dobrze w odsłuchu właściciela. Najpierw zbuduj najmocniejszą sekcję, potem resztę.

## 3. Brzmienia
- Synteza zgodnie z `05-sound-design.md`. Sample perkusyjne wybieraj w Loopcloud (`find_samples` i `find_similar` z dopasowaniem tonacji i BPM).
- Kanały audio ze stemów i sampli dodaje `local/arrangement_build` (pole `new_channels`).

## 4. Aranżacja
- Szkic sekcji: `local/arrangement_plan` (takty → czasy).
- Budowa Playlisty: `local/arrangement_build` (patterny i fragmenty audio w taktach; nowy plik .flp z szablonu).
- Zasady fraz, energii i przejść są w `04-aranzacja.md`.

**Bramka:** cały utwór gra od początku do końca bez dziur, a każda sekcja wnosi zmianę.

## 5. Miks
- `mix_create_gain_stage_plan`, potem `mix_create_plan`, `mix_doctor`, `mix_masking_recommendations`. Zmiany wykonują `fl_set_mixer_volume_db`, `fl_set_track_eq`, `fl_set_plugin_param`, `plugins_load`.
- Zasady są w `06-miks.md`. Porównuj z referencją przy wyrównanej głośności: `audio_compare_files`, `mix_reference_recommendations`.

**Bramka:** premaster bez clippingu, z zapasem (szczyt około −6 dBFS), bez limitera na sumie.

## 6. Mastering
- Łańcuch, poziomy i pętla pomiaru są w `07-mastering.md`. Mierz po każdej zmianie (`audio_analyze_file`).
- Dwie wersje, jeśli trzeba: na streaming/YouTube i na klub.

**Bramka:** true peak ≤ −1 dBTP, LUFS w docelowym zakresie, brak słyszalnych zniekształceń, A/B z referencją przy wyrównanej głośności.

## 7. Render i dostawa
- Eksport przez UI FL (Ctrl+R, „Full song”). Stemy przez „Split mixer tracks”. CLI renderu nie działa przy otwartym FL.
- Pomiar końcowy i zapis wyników w notatce projektu.

## Zasada nadrzędna
Każda zmiana w FL wymaga **niezależnej weryfikacji**: odczytu PostFaderem, renderu albo pomiaru. Status „completed” zadania oznacza tylko, że kroki się wykonały, a nie że utwór jest dobry.
