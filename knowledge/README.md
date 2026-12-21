# Baza wiedzy FL Studio MCP

Baza wiedzy muzycznej (styl, harmonia, melodia, aranżacja, brzmienie, miks, mastering, referencje, sampling, techniki producentów) dla różnych modeli, użytkowników i projektów FL Studio. Przykłady projektów i profile osób nie są uniwersalnymi zasadami. Dostęp z MCP: narzędzie `kb` (`search`, `read`, `list`). Baza wspiera decyzje; sama nie jest silnikiem kompozycji ani dowodem jakości odsłuchu.

Baza wiedzy jest po polsku. Metoda pracy obejmuje też osobistą pamięć werdyktów odsłuchowych właściciela projektu; każdy użytkownik prowadzi własną, w tym wydaniu jej nie ma.

## Jak korzystać
1. **Zacznij od bieżącego briefu i `11-decyzje-produkcyjne.md`.** Profil osoby stosuj tylko wtedy, gdy wskazano go w projekcie i preferencja jest potwierdzona. Nie zgaduj ulubionego gatunku z poprzednich zleceń.
2. Znajdź rozdział dla zadania (tabela niżej) i pracuj według jego **checklisty**.
3. Liczby w tych plikach to **punkty startowe, nie reguły**. Ostateczną decyzję podejmuje słuch właściciela projektu, a weryfikację dają pomiar (`audio_analyze`) i porównanie z referencją przy wyrównanej głośności.
4. Gdy rozdział podaje źródło, liczba pochodzi stamtąd (lista w `99-zrodla.md`). Wiedzę ogólną (teoria muzyki, praktyka studyjna) oznaczono jako „praktyka”.
5. Pomiary nie dowodzą walorów artystycznych. Rozdzielaj poprawność pliku, pomiar sygnału, ocenę odsłuchową i akceptację użytkownika. Brak odsłuchu oznacz jawnie.
6. Pierwszeństwo ma aktualne polecenie, potem brief projektu, następnie jawnie wskazany i potwierdzony profil. Przykłady i heurystyki z bazy nie mogą nadpisywać tych ustaleń.

| Zadanie | Plik |
|---|---|
| Techno: czym różni się od eurodance i trance, odmiany, warstwy, groove, aranżacja, jak pracują producenci, lista kontrolna i lista błędów (rozpoznanie ze źródłami, 20.11.2026) | `24-techno-kompozycja-i-warsztat.md` |
| Praktyczne karty technik: melodia, groove, chopping, resampling, przejścia | `20-karty-technik-i-instrukcje.md` |
| Sześć blueprintów aranżacji i warunki wydania template’u | `21-blueprinty-i-przyszle-template.md` |
| Ponownie sprawdzone źródła, korekty i ścieżka nauki | `22-zrodla-i-korekty-researchu.md` |
| Dokładne nuty i rytmy do autorskiego ćwiczenia ośmiotaktowego | `przyklady/01-harmonia-i-groove.md` |
| Wyszukiwanie MIDI/nut, credits, identyfikacja brzmień i wiele referencji | `14-research-utworow-i-identyfikacja-brzmien.md` |
| Sampling, tempo/pitch, audio → MIDI, kick/bas | `15-sampling-audio-midi-i-rekonstrukcja.md` |
| Podstawy warsztatu z ćwiczeniami: rytm, głosy, synteza i audio | `17-podstawy-warsztatu-i-cwiczenia.md` |
| David Guetta: źródła, kompozycja, kick/bas, remiks i ćwiczenia | `18-david-guetta-warsztat.md` |
| Decyzje muzyczne, dopasowanie wokalu, kryteria jakości | `11-decyzje-produkcyjne.md` |
| Cały proces: od pomysłu do mastera, mapa narzędzi MCP | `01-proces-produkcji.md` |
| Skale, tonacje, akordy, progresje, Camelot | `02-harmonia.md` |
| Melodia, hook, linia basu, groove | `03-melodia-bas-groove.md` |
| Struktura, frazy, krzywa energii, przejścia, szablony gatunków | `04-aranzacja.md` |
| Brzmienia z syntezy: bas, lead, pad, pluck, perkusja | `05-sound-design.md` |
| Miks: gain staging, EQ, kompresja, sidechain, stereo, głębia | `06-miks.md` |
| Mastering: poziomy dla platform, łańcuch w FL, weryfikacja | `07-mastering.md` |
| Analiza gotowych utworów (referencje) | `09-analiza-referencji.md` |
| Źródła | `99-zrodla.md` |

Rozdziały 01, 09, 15 i 21 podają nazwy narzędzi starego brokera i PostFadera. Odpowiedniki w serwerze `fl-studio`: `local/analyze_structure` -> `plan_check` (`structure`); `postfader/audio_analyze_file`, `audio_compare_files`, `audio_estimate_tempo_and_key` -> `audio_analyze` (`loudness`, `compare`, `tempo_key`); `local/arrangement_build`, `project_verify` -> `flp` (`build`, `verify`) i `music_run`; `postfader/fl_save_new_version` -> `fl_save_version`; `local/kb_search`, `kb_read` -> `kb`; `compose_*`, transkrypcja melodii i sound selection nie istnieją (nuty od modelu przez MusicPlan). Rozdziały o samym systemie (stary broker, audyt, Remote, trasy) są w lokalnym archiwum.

Utrzymanie: zapisuj pochodzenie, datę, zakres i poziom pewności. Pomiary nagrań należą do referencji/projektów, preferencje do opcjonalnych profili. Główne rozdziały zawierają teorię i procedury. Dla liczby podaj metodę i jednostkę. Źródło pod rozdziałem nie oznacza, że potwierdza każde jego zdanie.
