# Próba 15.11.2026: edycja nut w otwartym projekcie (Claude Code)

Projekt testowy `projects/_live-tests/20261115/edit-loop-scratch.flp`† (kopia
`projects/m1-eight-bars/p6-donor/mix.flp`†), FL 26.1.7, panel Gophera nieużywany.
Dowód: `raw/edit-loop-20261115.json`. Skrypt: `scripts/live_edit_loop.py`.

## Wynik

`fl_edit_project` wykonało pełną pętlę bez Piano Roll i bez wejścia z pulpitu:

| Krok | Wynik |
|---|---|
| Zgodność otwartego projektu z plikiem (sygnatura) | zgodna |
| Zapis nowej wersji przez mostek | `edit-loop-scratch_2.flp` |
| Budowa pliku z dopisanym patternem (4 nuty na kanale FLEX) i klipem | `edit-loop-scratch_2-edit-<czas>.flp` |
| Porównanie: zmienione tylko żądane pattern i klip | zgodne |
| Otwarcie w tej samej sesji FL | zastosowano, sesja przeładowana, sygnatura zgodna |
| Odczyt po: liczba patternów | 11 → 12 |
| Tryb zapisu po przeładowaniu | wyłączony (zgodnie z opisem) |
| Zatrzask | brak |

Treści nut nie da się odczytać z żywego FL. Dowodem nut jest zawartość pliku i
liczba patternów; `verified` pozostaje `null` (brak dowodu tożsamości pliku).

## Co próba wyłapała

Pierwsze wywołanie przez narzędzie MCP zostało odrzucone
(`PROJECT_FILE_MISMATCH`): wewnętrzne sprawdzenie sygnatury czytało playlistę
przez `fl_state` z nowym limitem rozmiaru, dostawało przycięty widok i nie
widziało nazw ścieżek. Ten sam błąd dotyczył `fl_open_project` dla projektów z
nazwanymi ścieżkami playlisty i skończyłby się zatrzaskiem. Poprawione:
sprawdzenia wewnętrzne czytają pełny wynik. Wykryte dopiero na żywym FL, bo
atrapy w testach zwracały krótkie playlisty.

## Zwalnianie portu MIDI

Skrypt z osobnego procesu połączył się z FL, mimo że serwer MCP w Claude
wcześniej czytał stan. Serwer zwolnił port po bezczynności, więc dwa procesy
mogą pracować na zmianę.

---

# Nagrywanie automatyzacji: działa, a zapis w pliku jest odczytany

Kopia testowa `projects/_live-tests/20261115/blocked-ops-scratch.flp`†. Dowód:
`raw/automation-record-20261115-ordered.json`. Analiza przyczyn:
`docs/BLOCKED-OPERATIONS-ANALYSIS.md`.

## Kolejność, która zadziałała

1. tryb zapisu włączony,
2. `transport.precount` wyłączony (odliczanie blokowało start odtwarzania przy nagrywaniu),
3. `transport.playing` włączone,
4. `transport.recording` włączone w trakcie odtwarzania,
5. `automation.record_value` (głośność ścieżki miksera 16: 0,8 → 0,5),
6. nagrywanie wyłączone, stop, precount przywrócony.

Mostek: `control_value_verified: true`, `capture_conditions_held: true`,
`process_rec_event_result: 8000`. Niezależny odczyt: głośność ścieżki 16 = 0,5.
Mostek sam zgłasza `verified: false`, bo nie umie odczytać zapisanego zdarzenia,
więc stos zakłada zatrzask; to decyzja stosu, nie błąd FL. Drugie wywołanie
zostało odrzucone, bo ośmiotaktowy utwór skończył grać (wymaga odtwarzania).

## Dowód zapisu zdarzenia: porównanie plików zapisanych przez FL

Po próbie zapisano nową wersję (`blocked-ops-scratch_2.flp`). Różnice zdarzeń
względem pliku sprzed próby:

| Zdarzenie | Przed | Po |
|---|---|---|
| 223 | brak | 1 rekord 12 bajtów: `(tick 1346, id 0x74001FC0, wartość 8000)` |
| 216 | 1 rekord | 2 rekordy: doszło `(tick 0, id 0x74001FC0, wartość 12800)` |
| 202 | 112 bajtów | 120 bajtów |

Odczyt: 223 to nagrane zdarzenia automatyzacji (pozycja w tickach, identyfikator
kontrolki zgodny z `event_id` z mostka, wartość 8000 = 0,5 × 16000), 216 to
wartości początkowe kontrolek (12800 = 0,8 × 16000, stan sprzed nagrania).
Automatyzacja nagrana przez mostek jest więc w projekcie jako zdarzenia, a nie
jako klip automatyzacji (liczba kanałów bez zmian: 20).

To jedna para plików i jedna kontrolka. Znaczenie zdarzenia 202 i układ dla
innych kontrolek są nieustalone.

## Automatyzacja na całą długość utworu (pas automatyzacji, MusicPlan 1.5)

Plan `projects/m1-eight-bars/music-plan-auto-a.json`† (automatyzacja bez `part`),
render przy zamkniętym FL do `projects/m1-eight-bars/p8-lane/`, ze stemami.
Wynik `run.json`: status `ok`, żadnego niezaliczonego sprawdzenia;
`automation_lane`: wzorzec 10, ścieżka 7, 8 taktów, 3072 ticki, 113 zdarzeń.

| Stem | RMS na takt (dB), takty 1–8 |
|---|---|
| bass (automatyzowany) | -25,3 / -29,0 / -34,0 / -40,4 / -38,6 / -31,2 / -24,3 / -20,4 |
| kick (bez automatyzacji) | -16,6 w każdym takcie |

Odczyt: głośność basu opada i wraca płynnie przez 8 taktów, bez powrotu do
wartości początkowej w takcie 5 (wersja przypięta do 4-taktowej partii
powtarzała krzywą z każdym klipem). FL przyjmuje wzorzec bez nut z własną
długością (zdarzenia 164 + 148) i odtwarza zdarzenia 223 przez cały klip.
To pomiar renderu, nie odsłuch. Sprawdzona jedna kontrolka: głośność insertu.

## Kompozyt `fl_set automation.record` przez narzędzie (próba 5a)

Surowy zapis: `docs/evidence/raw/live-trial5a-20261115.json`† (skrypt `scripts/live_trial5.py`, kopia robocza
`projects/_live-tests/20261115/trial5-scratch.flp`†). Kompozyt `fl.composite.automation.record` wywołany raz przez
wejście narzędzia `fl_set`. Siedem kroków w kolejności: precount wyłączony, odtwarzanie, nagrywanie włączone, zapis
wartości, nagrywanie wyłączone, stop, precount przywrócony. Każdy krok zastosowany (`applied`), `verified: true` wszędzie
poza krokiem "record value" (`verified: null`: mostek nie czyta zdarzenia z powrotem; jego własne dowody
wykonania przeszły). Sprzątanie wykonane, zatrzask nie założony. Stan po: zatrzymany, bez nagrywania, precount jak
przed, głośność insertu 16 wróciła do 0,8 (FL odtwarza wartość początkową po stopie na pozycji 0, spodziewane).

Dowód w pliku: nowa wersja zapisana `fl_save_version` (`trial5-scratch_2.flp`) zawiera zdarzenie 223 = jeden rekord
(tick 663, identyfikator kontrolki 0x74001FC0, wartość 8000) oraz zdarzenie 216 powiększone o rekord
(0, 0x74001FC0, 12800); plik sprzed próby nie miał żadnego z nich. Nagrana wartość 0,5 jest więc w projekcie.
Wniosek: `fl.composite.automation.record` ma dowód `native_test` (wpis w `native_evidence.json`). Sprawdzona jedna
kontrolka (głośność insertu); surowa `automation.record_value` zostaje `documented`.

## `plugin.param_option` krokowo (próba 5b)

Surowe zapisy: `docs/evidence/raw/live-trial5b-20261115.json`†, `docs/evidence/raw/live-trial5b2-20261115.json`†.
Kanał 4 FLEX, parametr 37 "Delay" (dwustanowy: opcje Off i On), `FL_BRIDGE_TIMEOUT=120`. Wywołania szły przez
wewnętrzną ścieżkę zapisu z obniżonym progiem dowodu (wtedy żadne narzędzie MCP nie udostępniało operacji).

| Wywołanie | Czas | Wynik |
|---|---|---|
| opcja Off (już wybrana), `steps` 2 | 1,92 s | zastosowane, mostek żywy |
| opcja Off, `steps` 8 | 2,12 s | zastosowane, mostek żywy |
| opcja Off, `steps` 16 | 2,62 s | zastosowane, mostek żywy |
| opcja Off, `steps` 64 | 4,92 s | zastosowane, mostek żywy |
| Off -> On, `steps` 8 | 2,22 s | wyświetlany tekst = opcja, wartość 0,0 -> 1,0 |
| On -> Off, `steps` 8 | 2,27 s | tekst i wartość z powrotem |

Paragony: `outcome` zastosowane, `verified: null` ze stosu. Powód (sprawdzony w surowym zapisie): reguła `verify` tej
operacji wtedy nie istniała (`verify: null`, "tylko własna flaga mostka"), więc stos nie robił odczytu po zapisie; własne
`verified` mostka było `true`, a dowód wykonania w odpowiedzi kompletny (wersja strażnika 1, zastosowany, stabilny, odcisk
i nazwa parametru). Zerwanie połączenia z 13/14.11 (ok. 2,5 min, przyczyna nieznana) NIE powtórzyło się i NIE jest wyjaśnione.

Zmiana po próbie: operacja ma niezależny dowód (odczyt `plugin.params` z `offset` = indeks parametru i `limit` 1,
`verified: true` tylko gdy wyświetlany tekst równa się opcji bez względu na wielkość liter), pre-check bieżącego tekstu
(`expected_before.display_text`), obowiązkowy odcisk wtyku i nazwę parametru oraz dowód wykonania. `native_test`,
wybieralna przez `fl_set`. To dowód z jednego wtyku (FLEX) i jednego parametru dwustanowego; operacja z wieloma
opcjami i inne wtyki nie były próbowane. Klient mostka czeka domyślnie 30 s bezczynności (twardy limit 5x, do 180 s);
zalecane `FL_BRIDGE_TIMEOUT` >= 120, żadne zachowanie serwera tego nie ustawia.

### Powtórka `plugin.param_option` nową strzeżoną ścieżką (po dodaniu reguły odczytu)

Po dodaniu reguły weryfikacji (odczyt `plugin.params`, porównanie wyświetlanej
wartości z opcją) próbę zmiany powtórzono na świeżej kopii
(`raw/live-trial5b3-20261115.json`): Off → On (2,62 s) i On → Off (2,77 s),
oba paragony `applied`, `verified: true` z niezależnego odczytu, dowód wykonania
mostka przyjęty, bez zatrzasku. Nadal jedna wtyczka i jeden parametr dwustanowy.

## Gopher: `new_chat`, `deny`, `resolve` na żywo (kopia `trial5c-scratch.flp`)

Zgoda właściciela z 15.11 na jedną prośbę w trybie akcji na kopii testowej.

| Krok | Wynik |
|---|---|
| `open_panel` (panel zamknięty) | otwarty trasą A, `outcome: applied` |
| `new_chat` na pustym czacie | dialog potwierdzony, ale `ok: false`: brak wcześniejszego tekstu, więc zmiany nie da się dowieść |
| `ask` tryb akcji: zmiana nazwy insertu 20 | Gopher odmówił (projekt ma 18 ścieżek miksera, insertu 20 nie ma); bez monitu o zgodę |
| `resolve` tej prośby (`project_checked: true`) | `resolved`, poprzedni status `completed`, prośba zarchiwizowana |
| `ask` tryb pytania: przegląd stanu projektu | monit „Allow review of project state?”, status `awaiting_approval` |
| `deny` z tekstem monitu | przycisk Deny naciśnięty przez InvokePattern, `outcome: applied`; Gopher odpowiedział, że nie ma dostępu |
| `new_chat` przy czacie z treścią | `ok: true`, `old_conversation_cleared: true` |

Po wszystkim `fl_state`: `unsaved_changes` 0, historia cofania 1/1, flaga zmian 0.
Kroki od `ask` wykonano narzędziem `gopher_ask` serwera MCP (skrypt
`scripts/live_trial5.py` zatrzymał się na pierwszym `new_chat`; surowy log
`raw/live-trial5c-20261115.json` obejmuje tylko początek). Odpowiedzi Gophera są
niezaufane; treść monitu w trybie akcji nie została sprawdzona, bo się nie pojawił.

### `plugin.param_option`: poprawka po recenzji Codexa (wiązanie odczytu z celem)

Recenzja (15.11): odczyt po zapisie porównywał tylko wyświetlaną wartość, więc
identyczna etykieta On/Off pod tym samym indeksem innej wtyczki lub parametru
dałaby `verified: true`. Poprawka: odczyt po zapisie i kontrola przed wysłaniem
sprawdzają też `target_fingerprint` i nazwę parametru z `expected_before`.
Powtórka na żywo (`raw/live-trial5b4-20261115.json`): Off → On (2,57 s) i
On → Off (2,47 s), `verified: true`, wszystkie trzy sprawdzenia zgodne
(wartość, odcisk celu, nazwa). Odcisk opisuje tożsamość logiczną; nie rozróżnia
dwóch identycznych instancji w tym samym slocie.

## Rozszerzony skrypt mostka, etap 1 (odczyty) na żywo

Skrypt wgrany instalatorem do folderu danych FL (uwaga: FL trzyma dane poza
domyślnym folderem Dokumentów; instalator trzeba wywołać z `--user-data-dir`,
ścieżka jest w rejestrze FL jako „Shared data”). Przed wgraniem, na starym
skrypcie, nowe odczyty odmawiały z `BRIDGE_SCRIPT_OUTDATED` (zachowanie zamierzone).
Po restarcie FL (`raw/bridge-reads-20261115.json`): połączenie zgłasza skrót
nowego skryptu; `markers`: 0 znaczników (projekt ich nie ma); `shuffle_rec`:
wartość 0 przy zakresie 2^30 (znaczenie niezweryfikowane: brak próby z niezerowym
swingiem); `api_inventory`: 11 modułów odczytanych w całości.

Wnioski ze spisu API (FL 26.1.7): są `patterns.clonePattern`, `movePattern`,
`duplicatePatternData`, `channels.getSwing`/`setSwing`, `FPT_Save`; nie ma
funkcji usuwania wzorca ani kanału, przestawiania i usuwania efektów miksera,
ładowania próbki do kanału, tworzenia klipów playlisty ani gettera czasu znacznika.

# Mostek etap 2 — próba na żywo (live_trial6)

To jest test kontrolny (odczyty, zapisy i niezależne odczyty po zapisie), nie odsłuch. Nic z tej próby nie ocenia
brzmienia.

## Środowisko

- FL Studio Producer Edition v26.1.7, build 5654.
- Skrypt mostka (LF sha256) w ostatnim przebiegu:
  `ab998d33788957e64ff76e5b29c0bf57cce59730e51d11a86e6584d3dad0ca89`; pierwszy przebieg szedł na poprzednim skrypcie
  (`317476e5…`).
- Kopie robocze w `projects/_live-tests/20261115/`: `phase2-trial6-a.flp` (przebieg 1, poprzedni skrypt),
  `phase2-trial6-b.flp` (ostatni przebieg).
- Przebieg był związany z kopią roboczą: jeden proces FL64, wiersz poleceń i tytuł okna wskazują ten plik, zgodny podpis
  treści i przypięty odcisk sesji. Projekt właściciela nie był dotykany.

## Przebiegi

Surowe zapisy: `raw/live-trial6-20261115.json`, `raw/live-trial6b-20261115.json`, `raw/live-trial6c-20261115.json`.

| Przebieg | Plik surowy | Wynik |
|---|---|---|
| 1 | `live-trial6-20261115.json` | `arrangement.add_markers` OK. `pattern.clone` zastosowane (11 → 12), ale własna kontrola mostka nie przeszła na pozycyjnych nazwach domyślnych: `verified` false, zapisy zatrzaśnięte, stan sprawdzony, zatrzask potwierdzony (`fl_write_ack`). |
| 2 | `live-trial6b-20261115.json` (ten sam skrypt) | `channel.swing_get` odrzucone: `channels.getSwing() takes no arguments (1 given)`; żaden setter nie został wywołany. `creative.prepare_piano_roll` zastosowane: pattern 12 wybrany, Piano Roll widoczny, ale wybrany kanał został 5 zamiast żądanego 4, więc `verified` false; zatrzask, sprawdzenie stanu, potwierdzenie. |
| 3 | `live-trial6c-20261115.json` (poprawiony skrypt) | `arrangement.add_markers`: zastosowane, `verified` true, `verified_complete` false (`time_ticks` niesprawdzone); znaczniki 0 → 2, nazwy MCP-T6-A i MCP-T6-B. `pattern.clone`: zastosowane, `verified` true, `verified_complete` false; liczba wzorców 11 → 12, zaznaczenie przeszło ze wzorca 1 na 2; nowego indeksu nie da się jednoznacznie ustalić, bo wiele wzorców ma identyczne wiersze. |

Obserwacja: dodanie znaczników zwiększyło historię cofania o 3, nie o 2, więc cofania nie próbowano.

## Wnioski

- Awansowane do `native_test` (oba tylko częściowo zweryfikowane): `arrangement.add_markers` (licznik i nazwy; czasów
  nie da się odczytać) oraz `pattern.clone` (liczba i kolejność dotychczasowych wzorców; treść klonu niesprawdzona).
  Odczyty `fl.state.markers` i `fl.state.api_inventory` mają wpisy w `native_evidence.json` (źródło
  `raw/bridge-reads-20261115.json`).
- Nadal wyłączone lub bez dowodu: `pattern.move` (wyłączone), `channel.swing` i `channel.swing_get` (wyłączone: getter
  nie przyjmuje argumentów), `project.save` (wyłączone do czasu powiązania pliku z sesją, w tej próbie nie
  wywoływane), `creative.prepare_piano_roll` (w przebiegu 2 nie zmieniło wyboru kanału; przyczyna ustalona i poprawiona, zob. część
  "Piano roll i grupa kanałów"), `fl.state.shuffle_rec` (znaczenie wartości niezweryfikowane).

## Piano roll i grupa kanałów — przyczyna i poprawka

Surowy zapis: `raw/piano-roll-group-20261115.txt` (FL 26.1.7, kopia robocza projektu próbnego, 15.11.2026). To test
kontrolny, nie odsłuch.

- Przyczyna: `channels.selectOneChannel(indeks, True)` po cichu nic nie wybiera, gdy kanał nie należy do grupy kanałów
  wyświetlanej w Channel Rack (zaobserwowano dla klipów audio 5 i 6, klipu automatyzacji 13 i generatora 14 projektu
  próbnego). `channels.getRecEventId(indeks)` przyjmuje GLOBALNY indeks kanału.
- Pierwsza hipoteza (identyfikator zdarzenia według pozycji w grupie) została sprawdzona na żywo i była błędna: dla
  kanału 4 otworzyła się wtedy nasza karta Piano Roll kanału 18. Zmianę cofnięto.
- Poprawka w skrypcie mostka: `_displayed_group_position` i `_require_displayed_channel` czytają
  `channels.channelCount(False)` i `channels.getChannelIndex(pozycja)`. Gdy odwzorowanie da się odczytać, a GLOBALNY
  indeks kanału nie leży w wyświetlanej grupie, uchwyt zgłasza `CHANNEL_NOT_IN_DISPLAYED_GROUP` przed jakąkolwiek zmianą.
  Gdy `getChannelIndex` nie istnieje, odczyt się nie udaje albo odwzorowanie ma duplikaty, kontrola jest pomijana
  (`displayed_group_checked` false). `channel.select` i `creative.prepare_piano_roll` wołają ją przed pierwszą mutacją.
- Wynik na żywo: kanały 0, 1 i 4 (w wyświetlanej grupie): `channel.select` zastosowane i zweryfikowane,
  `creative.prepare_piano_roll` zastosowane i zweryfikowane (zaznaczony kanał równa się żądanemu, wzorzec wybrany, Piano
  Roll widoczny). Kanały 5, 6, 13, 14: odrzucone, nic się nie zmieniło (host z ostrożności klasyfikuje odmowę uchwytu
  jako wynik nieznany z zatrzaskiem; stan sprawdzono i za każdym razem był bez zmian).
- Skrypt mostka po poprawce: LF sha256 `ade7470e50202f2461ca0b5fd130a652d0d1c38fc05f993d0dbd52a16e660ba9`.
- Testy na atrapach (`tests/vendored/test_bridge_phase2.py`, `check_displayed_group`): kanał w grupie działa i zgłasza
  `displayed_group_checked`; kanał poza odwzorowaniem jest odrzucony bez wywołania `selectOneChannel`, `jumpToPattern`,
  `openEventEditor` ani `showWindow`; brak `getChannelIndex`, wyjątek odczytu lub duplikaty pomijają kontrolę;
  `getRecEventId` dostaje indeks globalny także wtedy, gdy pozycja w grupie jest inna.
- Wniosek: `creative.prepare_piano_roll` awansuje do `native_test` z ograniczeniem do kanałów wyświetlanej grupy;
  `channel.select` zostaje `native_test` z tym samym ograniczeniem. W FL trzeba pokazać grupę „All"; API FL nie ma funkcji
  zmiany grupy kanałów.

† Not included in the public release / poza wydaniem publicznym.
