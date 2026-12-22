# Druga próba nowego serwera na żywym FL — wynik, 14.11.2026 (Claude Code)

> Kopia raportu z `audit/restructure/`. Surowe pliki JSON (`live-*.json`) są w lokalnym archiwum: `archive/audit/restructure/`. Kopie testowe FLP: `projects/_live-tests/` (lokalnie). Skrypty prób: `scripts/live_*.py`.


Zgoda właściciela z 13.11 na otwieranie FL i projekty testowe. Projekt:
`projects/_live-tests/20261114/live-trial2-scratch.flp`†, kopia
`projects/m1-eight-bars/p1/mix.flp`† (projekt zbudowany poza FL: 9 patternów,
FLEX-y, samplery). FL 26.1.7, transport MIDI. Skrypt: `scripts/live_trial2.py`.
Po próbie FL i loopMIDI zamknięte. Dowody: `live-trial2-20261114-*.json`.

## Wynik

- **Projekt zbudowany poza FL otwiera się w oknie FL** bez okien dialogowych,
  z patternami i instrumentami. To zamyka wątpliwość z M1.
- **Odczyt: 20 z 21 zakresów** działa, w tym sześć zakresów wtyczek dla
  generatora FLEX i dla efektu w mikserze. Jedyny wyjątek to `shuffle` (F48).
- **Zapis: 64 kroki, wszystkie zgodne z oczekiwaniem.** Każdy zapis z
  odciskiem sesji i stanem „przed”, niezależnym odczytem po i przywróceniem.

| Rodzina | Operacje sprawdzone na żywo |
|---|---|
| Patterny | nazwa, długość, wybór |
| Sekwencer | przełączenie dwóch kroków z `expected_digest` i przywrócenie |
| Mikser | panorama, wyciszenie, nazwa, separacja stereo, EQ, wysyłka, poziom wysyłki |
| Kanały | routing kanału na ścieżkę miksera |
| Wtyczki | parametr FLEX (obwiednia głośności, atak), wybór presetu i powrót |
| Transport | pozycja, tryb pętli, metronom, start i stop odtwarzania |
| Projekt | zapis nowej wersji (`live-trial2-scratch_2.flp`) |

Razem z próbą z 13.11: **23 z 46 operacji zapisu** i **20 z 21 zakresów
odczytu** mają dowód na żywym FL przez nowy serwer.

## Zapis nowej wersji

Mostek zapisał `live-trial2-scratch_2.flp`, flaga niezapisanych zmian spadła
do 0. Porównanie z plikiem źródłowym (`flp verify`): tempo, PPQ, metrum,
kanały, nuty patternów, klipy i metadane playlisty zgodne; **stan wtyczek
różny**. To oczekiwane po zmianie presetu i parametru FLEX-a oraz po tym, jak
FL sam zapisuje stan wtyczek, ale nie rozdzieliłem tych dwóch przyczyn.

## Uwagi

- Dla parametru wtyczki rejestr nie ma niezależnej weryfikacji
  (`verified: null`); skrypt sprawdził wartość osobnym odczytem mapy
  parametrów i zgadzała się.
- Pierwsze połączenie przeszło za każdym razem. Wczorajsze zrywanie się nie
  powtórzyło, więc poprawka z jednym ponowieniem nie była tu potrzebna.

## Nie sprawdzono na żywo (19 operacji)

kanał: nazwa, strojenie, wybór, solo; mikser: uzbrojenie, kolor, wybór
ścieżki, solo, głośność znormalizowana; playlista: nazwa i stan ścieżki;
wtyczki: wartość wyświetlana i opcja; cofnij, ponów; metrum; precount;
nagrywanie; `transport.stop`. Do tego cztery operacje domyślnie odmawiane
oraz Gopher.

---

# Trzecia próba, 14.11.2026 rano

Skrypt `scripts/live_trial3.py`, nowe kopie testowe w
`projects/_live-tests/20261114/` (`live-trial3-scratch.flp`,
`live-trial3e-scratch.flp`). Dowody: `live-trial3-20261114.json`,
`live-trial3e-20261114*.json`, dwa zachowane zatrzaski
`live-trial3-20261114-latch-*.json`.

## Sprawdzone na żywo (17 nowych operacji)

kanał: nazwa i kolor, strojenie, wybór; mikser: głośność znormalizowana,
kolor, uzbrojenie, solo, wybór ścieżki; playlista: nazwa i stan ścieżki;
wtyczka: wartość wyświetlana (FLEX, atak obwiedni 0% → 5% → 0%); transport:
precount, nagrywanie (włączone i wyłączone), stop; metrum 4 → 3 → 4; cofnij
i ponów (pozycja historii przesuwa się o jeden i wraca, stan projektu równy).

**Stan rejestru: 40 z 46 operacji zapisu i 20 z 21 zakresów odczytu z
dowodem na żywym FL.**

## Dwie operacje zablokowane po próbie

| Operacja | Co się stało | Decyzja |
|---|---|---|
| `channel.solo` | Solo działa, ale po jego wyłączeniu jeden kanał (16) miał inny stan wyciszenia niż przed. FL przy zdjęciu solo nie odtwarza wcześniejszych wyciszeń. | Domyślnie odmawiana, dopóki skutek uboczny nie jest obsłużony (zapamiętanie i przywrócenie wyciszeń). |
| `plugin.param_option` | Wywołanie na parametrze 37 FLEX-a („Delay”, opcja „Off”) zerwało połączenie z mostkiem na ok. 25 minut prób i skończyło się wynikiem nieznanym. Zatrzask zadziałał, kolejne zapisy były odmawiane. FL odpowiadał, ale mostek nie. | Domyślnie odmawiana do wyjaśnienia. |

Pozostałe cztery operacje bez dowodu (znaczniki, nagrywanie automatyzacji,
wyzwalanie nuty, losowanie Loop Startera) nie były próbowane.

## Błędy skryptu próby (nie stosu zapisu)

- `transport.stop` dostał jako stan „przed” pozycję utworu w trakcie
  odtwarzania. Pozycja się przesuwa, więc mostek odmówił, a ponieważ odczyt
  przed i po się różnił, wynik został uznany za nieznany i założył zatrzask.
  Zachowanie stosu poprawne; w skrypcie strażnikiem jest teraz tylko
  `playing`. Wniosek dla modeli: nie podawać pozycji jako stanu „przed”
  podczas odtwarzania.
- Po tej przerwie FL nadal grał; zatrzymany strzeżonym `transport.stop`.

## Otwarte

- Przyczyna zerwania połączenia przy `plugin.param_option`.
- `channel.solo`: bezpieczna wersja z przywracaniem wyciszeń.
- Gopher przez nowy serwer nie był próbowany na żywo.

---

# Czwarta próba, 14.11.2026 (przed południem)

Skrypt `scripts/live_trial4.py`, projekty `live-gopher-scratch.flp` i
`live-open-B.flp` w `projects/_live-tests/20261114/`. Dowody:
`live-trial4a-…json`, `live-trial4bc-…json`, zachowane zatrzaski
`live-trial4-20261114-*.json`.

| Co | Wynik |
|---|---|
| **Otwarcie projektu w działającym FL** (`fl_open_project`) | Działa. Uruchomienie `FL64.exe <plik>` przy działającym FL przekazało plik do tej samej sesji bez okna dialogowego. Odcisk sesji się zmienił, a tempo, liczba i nazwy kanałów zgadzają się z plikiem (22 patterny zamiast 9). Projekt był czysty. |
| `channel.solo_safe` | Działa. Wyciszony wcześniej kanał pozostał wyciszony po zdjęciu solo, wszystkie kanały wróciły do stanu sprzed solo. |
| `arrangement.add_markers` | Mostek wykonał (historia cofania +2), ale sam zgłasza `verified=false` i nie ma odczytu znaczników. Stos założył zatrzask zgodnie z regułą. Zostaje niewybieralna. |
| `channel.trigger_note` | Mostek potwierdził wysłanie nuty i jej wyłączenie. Efektu słyszalnego nie da się odczytać. |
| `automation.record_value` | Odmowa mostka: wymaga aktywnego odtwarzania. Wartość bez zmian. Nie sprawdzono przy odtwarzaniu. |
| `channels.rerollLoopStarterLoop` | Pominięte, w projekcie nie ma kanału Loop Starter. |
| Gopher `status` | Nowy serwer odczytał stan: FL działa, panel Gophera zamknięty. Pytanie i akcja czekają na otwarcie panelu przez właściciela. |

Nie sprawdzono: powrót do projektu A i odmowa `PROJECT_DIRTY` (skrypt
zatrzymał się na własnym błędnym założeniu, że projekty A i B różnią się
tempem lub kanałami).

---

# Korekta i próba po recenzji Codexa, 14.11.2026 wieczorem

Recenzja Codexa (wątek pary t-b3f6a85b6d, m-f6347f39ef9c) wykazała trzy luki.
Poprawione i sprawdzone ponownie na żywym FL (`raw/rereview-*.json`).

**Korekta wcześniejszego wyniku.** Wiersz „Otwarcie projektu … działa” w
czwartej próbie był sformułowany za mocno. Zmiana odcisku sesji dowodzi
przeładowania, a zgodność tempa i kanałów to tylko sygnatura zawartości. FL nie
udostępnia ścieżki załadowanego projektu, więc tożsamości pliku nie da się
dowieść. Narzędzie zwraca teraz `verified: null`, `identity_proof: "none"`,
`signature_match: true`.

| Co | Wynik po poprawkach |
|---|---|
| `fl_open_project` na czystym projekcie | Zastosowano, sesja przeładowana, sygnatura zgodna, `verified: null` |
| Pełna próba zapisów (`live_trial2.py`, sekcje b–f) | 64 kroki, wszystkie zgodne z oczekiwaniem, bez zatrzasku |
| Kontrola przed wysłaniem, dowód wykonania z mostka, niezależny odczyt | Działają na żywo dla miksera, kanałów, patternów, sekwencera, parametru FLEX, presetu i transportu |

Znalezione przez próbę: FL zgłasza `safe_to_edit` jako liczbę 1, a nowy kod
wymagał wartości logicznej, więc otwieranie zawsze odmawiało
(`raw/rereview-open-20261114-run1-flag-type.json`). Poprawione: 1 i 0 są
przyjmowane jako flaga, inne wartości oznaczają stan nieznany.

Koszt: jeden strzeżony zapis trwa ok. 7 s (ping, odczyt przed, zapis, odczyt
po; każde wywołanie MIDI 0,8–2 s).

---

# Próby 14.11.2026 nocą: Gopher, otwieranie panelu, instrumenty z dawcy

| Co | Wynik |
|---|---|
| Nowy serwer przez narzędzia MCP w Claude | `capabilities` zwięzłe, `fl_state`, `gopher_ask` działają z klienta |
| Gopher: dodanie kanału z wtyczką, efektu w mikserze, routing, sekwencer | działa, potwierdzone odczytem MIDI (`GOPHER-COVERAGE-20261114.md`) |
| Gopher: nuty, klipy playlisty, automatyzacja, znaczniki, preset | odmawia, podaje instrukcję ręczną |
| `gopher_ask approve` | działa na żywo: prośba „Allow review of project state?” zatwierdzona przez InvokePattern |
| `gopher_ask open_panel` | działa na żywo: po starcie FL panel zamknięty, cztery komunikaty PostMessage (Alt+F1) do okna FL otworzyły go bez zmiany fokusu; poziom B (SendInput z fokusem) nie był potrzebny |
| Instrumenty z dawcy (MusicPlan 1.3) | render `projects/m1-eight-bars/p6-donor`: status ok, stemy `flex2` (−28,6 dB RMS) i `snare2` (−34,0 dB) słyszalne; projekt otwarty w FL: kanał 18 to FLEX z presetem dawcy „PLK Nasim” (odczyt `current_preset`) |

Nie sprawdzono: instrument z dawcy, którego stan wtyczki odwołuje się do
zasobów spoza tego komputera; efekty miksera dawcy nie są kopiowane.

† Not included in the public release / poza wydaniem publicznym.
