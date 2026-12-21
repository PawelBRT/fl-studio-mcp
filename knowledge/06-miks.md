# Miks

## Kolejność pracy (praktyka; kolejność za beatstorapon)
1. **Balans głośności i panoramy** bez wtyczek. Zacznij od stopy i basu, potem element prowadzący (lead lub wokal), potem reszta.
2. **Wybierz właściciela dołu**: stopa albo bas dominuje w 40–60 Hz, drugie ustępuje.
3. **Tnij tylko udowodnione konflikty** (`mix_masking_recommendations`, `audio_analyze_masking`). Nie EQ-uj wszystkiego profilaktycznie.
4. **Kontrola dynamiki**: kompresja i sidechain.
5. **Przestrzeń**: pogłos i delay przez sendy.
6. **Porównanie z referencją przy wyrównanej głośności.**
7. **Zostaw zapas pod mastering**: unikaj niezamierzonego clippingu. −6 dBFS to możliwy punkt roboczy, nie obowiązkowy standard. Zapisz, które procesory sumy są częścią zamierzonego brzmienia.

## Gain staging (praktyka)
- Ścieżki w okolicy −18 dBFS RMS (około −12 dBFS w szczycie) dają zapas i właściwą pracę wtyczek modelujących sprzęt.
- Narzędzie: `mix_create_gain_stage_plan`. Zmiany wprowadza `fl_set_mixer_volume_db`, zawsze z odczytem po zmianie.
- Suma: szczyty od −6 do −3 dBFS przed masteringiem.

## Mapa częstotliwości (Produce Like A Pro, praktyka)
| Zakres | Charakter | Typowe działanie |
|---|---|---|
| < 30 Hz | rumble, niesłyszalne | usuwaj niepożądany rumble po sprawdzeniu; nie filtruj każdej ścieżki automatycznie |
| 40–60 Hz | „dół” stopy i subu | jeden właściciel |
| 50–80 Hz | „bottom” basu i stopy | |
| 120–240 Hz | pełnia, „fatness” werbla | |
| 200–500 Hz | błoto, buczenie, „boxy” (stopa ~400 Hz „hollow”) | wąskie cięcia na zbyt wielu ścieżkach |
| 500 Hz–1 kHz | „honk”, nosowość | |
| 2–5 kHz | obecność, czytelność; atak stopy 3–5 kHz | ostrożnie, bo łatwo o ostrość |
| 4–8 kHz | sybilanty (wokal 4–7 kHz), ostrość | de-esser, dynamiczne EQ |
| 6–10 kHz | sizzle hi-hatów | |
| 10–15 kHz | powietrze | szeroki, łagodny shelf |

Dobierz szerokość i wielkość korekcji do problemu. Kierunek ruchu EQ nie wynika z tabeli ani reguły „zawsze tnij wąsko”. Porównuj przy wyrównanej głośności.

## Stopa i bas (Armada Music University)
- **Dół mono.** Stopa mono. Na basie EQ w trybie mid/side z low-cutem na kanale side przy 120 Hz. Rdzeń 50–120 Hz zostaje w środku.
- **Sidechain.** Kompresor na basie z kluczem od stopy, hard attack, release taki, żeby bas wracał razem z wybrzmieniem stopy. Alternatywa to LFO lub volume shaper z wzorcem 4/4 albo ręczna automatyzacja. W FL: na kanale stopy włącz send do kanału basu jako „sidechain”, a w Fruity Limiter (tryb COMP) na basie wybierz ten sidechain jako wejście.
- **Strojenie tonalnej stopy** rozważ, jeśli jej długi ogon koliduje z basem. Krótka lub szumowa stopa nie wymaga obowiązkowego strojenia.
- **Przycinanie i crossfade** w miejscu nakładania się stopy i basu. Nie wycinaj całego ogona subu stopy.
- **Faza.** Sprawdź oscyloskopem albo korelacją w mono. Do wyrównania wolisz drobne opóźnienie niż obrót fazy.

## Kompresja (praktyka)
- Grupy perkusji: 2–4:1, attack 10–30 ms (żeby przepuścić transjent), release do tempa, redukcja 2–4 dB.
- Bas: 3–4:1, redukcja 3–6 dB plus sidechain.
- Wokal: 3–4:1, redukcja 3–6 dB, czasem dwa kompresory szeregowo po 2–3 dB.
- Kompresja równoległa (New York) na perkusji: mocna kompresja na sendzie domieszana 20–40%.

## Stereo i głębia
- Mono: stopa, sub, bas (dół), główny wokal, werbel.
- Szeroko: pady, supersawy, pogłosy, perkusjonalia. Hi-haty lekko z boku.
- Sprawdzaj kompatybilność mono: `audio_analyze_file` podaje `stereo.correlation`. Wartość poniżej około 0,3 to sygnał ostrzegawczy.
- Głębia: bliżej dają jasność, transjenty i głośność; dalej dają low-pass, więcej pogłosu i ciszej.
- Pogłos i delay jako sendy z high-passem (200–400 Hz) i low-passem (6–10 kHz) na powrocie, żeby nie zamulały.

## Narzędzia MCP do miksu
- Diagnoza: `mix_doctor`, `mix_masking_recommendations`, `audio_analyze_masking`, `mix_reference_recommendations`.
- Plan: `mix_create_plan`, `mix_create_gain_stage_plan`, `processing_plan`.
- Wykonanie (tryb zapisu, z odczytem po zmianie): `fl_set_mixer_volume_db`, `fl_set_mixer_pan`, `fl_set_track_eq`, `fl_route_channel_to_mixer`, `fl_set_mixer_send`, `plugins_load`, `fl_set_plugin_param`.
- Kontrola szczytów w trakcie odtwarzania: `mix_start_peak_watch` i `mix_get_peak_watch`.

## Checklista miksu
- [ ] Brak clippingu na kanałach i sumie, a suma ma szczyt w okolicy −6 dBFS.
- [ ] Dół mono, korelacja stereo dodatnia.
- [ ] Stopa i bas słyszalne osobno na małym głośniku (sprawdź sumę w mono i z low-cutem 100 Hz).
- [ ] Element prowadzący czytelny w każdej sekcji.
- [ ] Porównanie z referencją przy wyrównanej głośności (bez masteringu na miksie).
