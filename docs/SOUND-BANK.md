# Bank dźwięków (sound bank)

Stan: 15.11.2026. Kod: `fl_studio/bank/` (`store.py`, `phrases.py`, `audition.py`), narzędzie MCP `sound_bank`,
skrypty `scripts/bank_seed.py`† i `scripts/bank_audition.py`, dane `sounds/bank.json` (w gicie), wyniki w
`projects/_bank/` (poza gitem). Poziom dowodu: `synthetic_test` (atrapa renderera); prawdziwy render jeszcze nie był
uruchomiony.

## Po co

Zebrać brzmienia, które mogą trafić do utworu (próbki perkusyjne, kanały-dawcy z projektów właściciela), dać każdemu tę samą
krótką frazę testową, żeby brzmienia jednej roli dało się porównać na słuch, i zapisać **jego** decyzję.

## Zasada: decyduje tylko odsłuch właściciela

Pomiar (LUFS, szczyt, centroid, udział sub) opisuje nagranie; nazwa presetu lub kanału niczego nie dowodzi
(`AGENTS.md` reguła 5). Dlatego:

- każdy wpis zaczyna jako `untested`; odsłuch automatyczny nigdy nie zmienia werdyktu,
- werdykt `keep` / `reject` / `maybe` przyjmuje tylko `sound_bank` action `verdict` z `decided_by: "owner"` i słowami
  właściciela (`quote` albo `note`); model zapisuje to, co właściciel powiedział, nigdy własną ocenę z pomiarów,
- poprzedni werdykt trafia do `history` wpisu (data zastąpienia), nic nie jest nadpisywane bez śladu.

## Jak odsłuchać

FL musi być zamknięty (ten sam warunek co `music_run`). Przez skrypt (prawdziwy render, ok. 20-40 s na brzmienie):

```
python scripts/bank_audition.py --untested            # wszystkie bez odsłuchu i werdyktu
python scripts/bank_audition.py --ids <id> <id>       # wskazane
python scripts/bank_audition.py --untested --limit 5 --dry-run
```

albo `sound_bank {"action": "audition", "ids": [...]}`. Każde brzmienie:

1. Plan MusicPlan 1.4 budowany w kodzie na szablonie `rhythm-techno-v4`; `replace_playlist` potoku sprawia, że gra
   tylko to brzmienie. Próbka idzie przez kanał sampler szablonu (kick, clap, hat; snare przez kanał clap, bo szablon
   nie ma sampler snare'a) przez `"sound"` w części; kanał-dawca staje się wpisem `instruments` (nowy kanał, insert 0).
2. Fraza testowa z `phrases.py` (2 lub 4 takty, powtarzana do 4 taktów, ok. 7 s): `kick-4x4-2bar`, `clap-snare-2-4`,
   `hat-8-16-open`, `bass-a1-a2`, `lead-pluck-motif`, `pad-stab-triad`; każda z opisem, co ma odsłonić.
3. Render potokiem `music.pipeline.run` (bez stemów), potem pomiary `providers.analysis`: `lufs_integrated`,
   `true_peak_dbtp`, `rms_db`, `peak_db`, `crest_factor_db`, `spectral_centroid_hz`, `sub_share`, `stereo_width`,
   `stereo_correlation` (tylko pola, które istnieją; brak analizatora to `analysis_error`).
4. Podgląd z wyrównanym RMS (-20 dBFS całego pliku, szczyt najwyżej -1 dBFS, jedno stałe wzmocnienie): to wyrównanie RMS,
   nie LUFS; służy do porównania barwy, nie głośności. MP3 przez ffmpeg (jeśli jest w PATH), inaczej WAV, w
   `projects/_bank/previews/<nn>-<rola>-<id>.mp3`.
5. Odsłuch dopisany do wpisu. Nieudany render jest zapisany jako odsłuch ze statusem `failed` i nie jest ponawiany;
   partia idzie dalej. Wynik `render_unknown` zatrzymuje partię (renderer mógł jeszcze działać).

Po partii: `projects/_bank/LISTEN-<data>.md` (numerowana tabela: nr, proponowana rola, nazwa, źródło bez prywatnych
ścieżek, plik podglądu, uwagi) i po jednym pliku `GROUP-<rola>-<data>.mp3` na rolę (podglądy w kolejności numerów,
0,7 s ciszy między nimi; w liście są czasy startu, więc „bas nr 3" da się znaleźć po czasie).

## Jak podać werdykty

Odpowiadasz w czacie numerami z listy, np. „bas 13 zostaje, 14 odpada, 15 może". Model zamienia to na
`sound_bank verdict` (`id`, `status`, `roles`, `note` / `quote` z Twoich słów, `decided_by: "owner"`). `pick` (rola)
zwraca najpierw `keep`, potem `maybe`; `untested` tylko z `include_untested: true`; `reject` nigdy.

## Użycie w planie (MusicPlan 1.4)

`"sound": "<id>"` w części (brzmienie-próbka, zamiast `sample`) lub we wpisie `instruments` (brzmienie-dawca, zamiast
`kind` i `donor`). Nieznane id to błąd `SOUND_UNKNOWN`; werdykt inny niż `keep` daje ostrzeżenie `SOUND_NOT_KEPT`.
Rekord przebiegu (`run.json`) ma listę `sounds`. Szczegóły: `docs/MUSIC-PLAN-1.0.md`, sekcja 1.4.

## Ograniczenia

- Efekty insertów projektu-dawcy nie są kopiowane: brzmienie dawcy może brzmieć inaczej niż w jego projekcie.
- Próbka gra przez kanał szablonu i jego insert; poziom zależy od głośności tego kanału (np. stockowy hat jest cichy).
- Presety FLEX, które istnieją tylko w paczkach, nie dadzą się odsłuchać offline, dopóki FL nie zapisze ich w
  projekcie (stan presetu jest w zdarzeniu 213 kanału).
- Próbka musi być PCM/float WAV (podmiana próbki to sprawdza). Większość fabrycznych próbek FL (np. `909 Kick`,
  `Chromo Kick`, `909 Clap`) to WAV skompresowany Ogg Vorbis (znacznik formatu 0x674F): ani narzędzia, ani
  `soundfile`, ani ffmpeg ich nie czytają, więc `bank_seed.py` je pomija z powodem. Czytelne są m.in. `Basic 808 *`
  i ok. 80 kicków w `Drums\Kicks`.
- Pomiary opisują, nie oceniają; brak pomiarów długości ataku, zaniku i spadku wysokości 808 (luka z inwentarza).
- Fraza basowa gra A1-A2 (MIDI 33-45, C4 = 60), poniżej zakresu roli `bass` szablonu (36-67); kanał-dawca dostaje
  własny zakres 12-108.

† Not included in the public release / poza wydaniem publicznym.
