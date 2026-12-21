# Pętla edycji: nuty i klipy w otwartym projekcie (`fl_edit_project`)

Luka: nuty Piano Roll na żywo wymagają skrótu z pulpitu, którego polityka nie dopuszcza. Pętla obchodzi to plikami:

1. żywy projekt zapisywany jako NOWA wersja przez most (`project.save_new_version`, GuardedWriter);
2. zapisany plik edytowany OFFLINE builderem FLP (nowe lub zastąpione patterny z nutami na istniejących kanałach,
   nowe klipy playlisty) do kolejnego nowego pliku obok: `<zapisany>-edit-<UTC>.flp`, nigdy nie nadpisuje;
3. porównanie zapisanej wersji z edytowaną: poza żądanymi patternami i klipami nic się nie różni;
4. edytowany plik otwierany w działającym FL przez `fl_open_project` (projekt czysty i bezczynny);
5. kontrola wyniku.

Całość (od sprawdzenia blokady do kontroli końcowej) w jednym wspólnym zamku mutacji (`GuardedWriter.mutation`),
związana z `session_fingerprint`. Kod: `fl_studio/edit_loop.py`; testy: `tests/test_edit_loop.py`; narzędzie
`tools.fl_edit_project`; opis wywołania: `docs/TOOLS.md`. Stan: jedna pełna pętla sprawdzona na żywym FL 15.11 (`docs/evidence/LIVE-ACCEPTANCE-20261115.md`); poza tym testy na atrapach.

## Decyzje

- **Jaki plik jest otwarty.** FL nie podaje ścieżki projektu (`project.info`: tytuł, tempo, ppq, liczniki; nie ma flagi
  "zapisany"). Wywołujący podaje `project_flp`; narzędzie porównuje podpis treści żywego projektu z tym plikiem
  (`open_project.compare_loaded`: tempo, ppq, liczba i nazwy kanałów, typy warstwa/automatyzacja, nazwy ścieżek playlisty)
  PRZED zapisem; niezgodność: `PROJECT_FILE_MISMATCH`. Zapis wymaga projektu już zapisanego (kontrakt mostka), inaczej
  mostek odmówi. To podpis, nie dowód tożsamości.
- **Zapisana wersja.** Lista `*.flp` w katalogu `project_flp` przed i po `save_new_version`. Musi pojawić się dokładnie
  jeden nowy plik o nazwie `<rdzeń>_<n>.flp` (rdzeń = nazwa bez końcowego `_<n>`), nie starszy niż wywołanie (zapas 2 s na
  zegar i zaokrąglenia), o niezmiennym rozmiarze i czasie w dwóch kolejnych odczytach (co 0,5 s, do 30 s) i z nagłówkiem
  `FLhd`. Zero, dwa i więcej, stary albo inaczej nazwany: wynik `unknown` + blokada zapisu. Plik porównywany jest też z
  żywym projektem podpisem (`SAVED_VERSION_MISMATCH`).
- **Edycja z zapisanej wersji, nie z `project_flp`.** Zapisana wersja zawiera także niezapisane zmiany żywego projektu.
  Szablon: zapisana wersja z jej sha256, tempo i ppq z niej.
- **Porównanie** (`flp.verify.compare_projects` + ocena względem żądania): nagłówek, tempo, ppq, metrum, metadane
  playlisty, kanały, stany wtyczek (hash zdarzeń 213), nuty patternów spoza żądania, istniejące klipy (bez
  `replace_playlist`; liczba klipów = zapisane + żądane), a do tego identyfikatory zdarzeń, które zmieniły się poza
  `65`/`224` (miks, automatyzacja, ustawienia kanałów, znaczniki). Różnica: `EDIT_DIFFERS_OUTSIDE_REQUEST`, nic nie
  otwarte, oba pliki zostają.
- **`verified`** jak w `fl_open_project`: nigdy true; `null` + `signature_match` + `identity_proof: "none"`; false przy
  sprzeczności (podpis, brakujące żywe patterny); unknown i applied+false zakładają blokadę.
- **Dry run** (domyślny): tylko offline, nie dotyka FL, nie bierze zamka, nic nie loguje; buduje z `project_flp` do
  katalogu tymczasowego (żywe, niezapisane zmiany nie są w tym planie).
- Ograniczenia buildera, które przechodzą wprost: co najmniej jeden klip w żądaniu; `source.pattern` istniejący musi być
  użyty w playliście szablonu; nuty i klipy w całych tickach; nazwy patternów nie są zapisywane (`name` to etykieta).

## Ograniczenia (powiedz to użytkownikowi)

- Wczytanie projektu zmienia odcisk sesji i **wyłącza tryb zapisu** (narzędzie go nie włącza ponownie).
- **Historia cofania przepada**; okna wtyczek się zamykają.
- Stan wtyczek, które nie serializują się w pełni, może się różnić między żywą sesją a plikiem.
- Każda edycja zostawia **dwa pliki**: zapisaną wersję `_<n>` i edytowaną `-edit-<czas>`.
- Treść nut nie jest czytelna z żywego FL: dowodem są plik i liczba/długość patternów (`final_check`). Brak odsłuchu.
- Jeśli zmiana w FL nastąpi między odczytem a wczytaniem, zamek tego nie wyklucza.

## Założenia sprawdzane przez pierwszy bieg na żywo (`scripts/live_edit_loop.py`, 15.11)

Pierwszy bieg przeszedł pełną pętlę (zgodna sygnatura, zapis wersji, porównanie, otwarcie, patterny 11 -> 12, tryb zapisu wyłączony). Raport nie rozpisuje punktów 1-6 osobno; punkty 2, 3 i 6 wynikają z udanego porównania i otwarcia, pozostałe zostają założeniami.

1. FL nazywa zapisaną wersję `<rdzeń>_<n>.flp` obok pliku (dowód: `live-trial2-scratch_2.flp`) także gdy projekt nosi nazwę
   z `_<n>` lub z dopiskiem `-edit-...`; zapis kończy się w czasie 30 s.
2. Plik zapisany przez FL parsuje się i serializuje builderem bez zmiany zdarzeń poza `65`/`224` (inaczej
   `EDIT_DIFFERS_OUTSIDE_REQUEST`; wtedy diagnoza wg `comparison.opaque_changed_event_ids`).
3. Podpis zapisanej wersji zgadza się z żywym projektem zaraz po zapisie, a `unsaved_changes` wynosi wtedy 0.
4. `fl_state patterns`: `length` w beatach, liczba patternów ≥ numer najwyższego edytowanego, długość = pełne takty z
   zakresu nut (wiersz informacyjny).
5. Po wczytaniu `ping.verified_writes_enabled` jest false (tryb zapisu zresetowany) i odcisk sesji się zmienia.
6. Pusty slot patternu używany przez `replace_pattern` i `add_pattern` w pliku zapisanym przez FL (a nie w szablonie)
   jest akceptowany przez builder.
