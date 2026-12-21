# Brak łączności MIDI i loopMIDI — procedura diagnostyczna

> Przeniesione z bazy wiedzy (rozdział 26, incydent 25.10.2026). W nowym serwerze stan połączenia czyta
> `fl_state` z zakresem `connection`; nazwy narzędzi starego brokera (np. `fl_diagnose_connection`) odpowiadają
> temu zakresowi. Port MIDI nazywa się nadal `PostFader`; skrypt mostka to `fl_studio/bridge/fl_script/`.

Zakres: Windows, Universal Bridge i loopMIDI. To procedura diagnostyczna,
nie nowy transport ani dowód, że każdy timeout ma tę samą przyczynę.

## Co potwierdzono

25.10 FL działało i odpowiadało na Windows, Script output kończył się `ready: MIDI`,
a wejście i wyjście PostFader były aktywne na porcie42. Serwer nie otrzymywał hello.
Natywna konsola potwierdziła właściwy source80d8ed92, assignment `(True, ready)`
i działające OnIdle. Dopiero panel loopMIDI pokazał `PostFader [muted]`.
Po odciszeniu portu odczyty MCP natychmiast wróciły. Samo podniesienie okna FL,
Reload script, refresh urządzeń i restart bezczynnego brokera wcześniej nie pomogły.

Odciszenie zaobserwowano po aktywności użytkownika: automat dostał komunikat o
interakcji użytkownika i ponownie odczytał stan. Nie przypisywać tej akcji Codexowi.
Nie wyłączono wykrywania sprzężenia ani nie zmieniono progu5000komend/5s.
Powód pierwotnego mute jest NIEUSTALONY: możliwa akcja ręczna albo wykrycie ruchu
przez loopMIDI. Sam licznik51387140bajtów nie dowodzi pętli ani czasu jej wystąpienia.

## Kolejność kontroli dla modeli

1. Nie ponawiaj niepewnej mutacji. Sprawdź status zadania i dopiero potem
   `fl_state` (zakres `connection`). Oddziel brak hello od błędu tożsamości odpowiedzi.
2. Sprawdź, czy proces FL faktycznie działa w odpowiedniej sesji Windows.
   Ograniczona lista procesów może być niepełna. Nie wyciągaj wniosku „FL zamknięte”
   wyłącznie z braku wpisu w jednym narzędziu; 25.10 drugi odczyt wykazał PID43740.
3. `ready: MIDI` potwierdza inicjalizację skryptu, nie dostarczenie pakietu do hosta.
   Obsłuż osobno aktywne wejście i powiązane wyjście oraz ich zgodny port.
4. Jeżeli nazwa urządzenia istnieje, lecz host nie otrzymuje hello, sprawdź również
   mute w aplikacji wirtualnego kabla. Standardowe wyliczenie portów MIDI nie
   wystarcza do odczytania tego stanu. Ten krok wymaga obecnie panelu loopMIDI;
   nie twierdzić, że MCP automatycznie rozpoznał mute.
5. Odczytaj stan, liczniki i ustawienia feedback przed ewentualnym odciszeniem.
   Nie zmieniaj progów ani nie wyłączaj ochrony, żeby ukryć problem. Nie twórz
   portu o podobnej nazwie i nie kasuj działającego portu w ramach „naprawy”.
6. Po przywróceniu transmisji: jawny handshake, zgodny source/sesja, diagnostyka
   `response_identity_enforced=true`, brak przyrostu konfliktów, dwa zgodne odczyty.
   Read-only sonda nazw nie uruchamia fill/reroll ani nie potwierdza ich semantyki.
7. Sprawdź, czy port pozostaje odciszony i ruch jest ograniczony. Kolejne mute lub
   gwałtowny wzrost ruchu oznacza przerwanie testu i analizę źródeł/tras, nie pętlę
   automatycznych prób odciszania. Nie uruchamiaj okresowego odpytywania modeli.
8. Udokumentuj granice porównania: przy niedostępnym stanie przed odzyskaniem
   nie deklaruj niezmienności całej sesji. Dopiero osiągalny baseline pozwala
   porównywać dirty/undo/liczniki i transport podczas następnych odczytów.

## Związek z weryfikacją odpowiedzi

Instalator stempluje skrypt źródłowym SHA256. Host po spójnym ping v1 przypisuje
odpowiedzi do sesji/source i adresuje dalsze żądania. Własne stare epoki dostają
jawną odmowę; cudze adresy pozostają ignorowane. Nie jest to uwierzytelnienie
kryptograficzne ani ochrona przed wykonaniem nieguardowanego polecenia przez
stary skrypt. Nie wolno traktować odmowy jednego RPC jako dowodu, że cały
wieloetapowy workflow nic nie wykonał.

Ręczna kopia bez stempla pozostaje legacy z nieznanym pochodzeniem. Nowoczesny
klient po wcześniejszym związaniu nie przyjmuje downgrade. Dodatkowy zakaz zapisów
legacy na poziomie brokera jest pomysłem P3, obecnie NIE wdrożonym. Domyślna
instalacja25.10 jest ostemplowana, a native odbiór odbył się z writes disabled.

Dowody: odbiór natywny etapu 1s i ustalenia F40-F42 w lokalnym archiwum (`archive/audit/`).
Informacja producenta o wirtualnych portach i działaniu w tray:
https://www.tobias-erichsen.de/software/loopmidi.html . Ta strona nie dowodzi
przyczyny lokalnego mute; progi i stan pochodzą z faktycznie odczytanego panelu.

## 25.10 — NeuralNote współdzieli port sterowania (F42)

Właściciel wskazał program „NeutralNote”; instalacja to NeuralNote 2.1.0.
Odczyt zapisanej konfiguracji NeuralNote.settings potwierdza PostFader jednocześnie
jako defaultMidiOutput i włączone MIDIINPUT. Plik zmodyfikowany 08:03:34 UTC,
przed odzyskaniem połączenia MCP o 08:42 UTC. To dowód współdzielenia magistrali,
nie dowód historycznej pętli ani automatycznego mute. Właściciel podał możliwe użycie
wysyłania MIDI do FL, nie pewność przyczyny. Nie uruchamiano NeuralNote, nie
odtwarzano MIDI ani nie zmieniano konfiguracji. Nie utożsamiać shouldMuteInput
z wyciszeniem portu loopMIDI. Zabezpieczenie feedback pozostaje włączone.

Zalecana separacja: PostFader tylko dla MCP; materiał muzyczny przez eksport/import
.mid albo osobny, świadomie skonfigurowany port jednokierunkowy. Usunięcie PostFader
z wejścia/wyjścia NeuralNote NIE jest jeszcze wdrożone. Przy wdrożeniu sprawdzić
stan aplikacji i zachować kopię ustawień; nie nadpisywać jej stanu w pamięci.
Dowód: external temp flmcp-neuralnote-routing-20261025-y5eayixx/routing-evidence.json;
SHA256 konfiguracji c7b2f15ccced24a1860a4b6f6689b5093dd111eb47ce3446517470c193368d63.
Zapisano wyłącznie pola routingu; filterState/audio nie kopiowano do raportów.
F42 pozostaje otwarte. Następny krok: rozdzielenie tras muzycznych i sterowania,
a następnie ograniczony odbiór łączności; testy F13/F29 nadal na wydzielonej kopii.

Oficjalny projekt NeuralNote opisuje eksport MIDI do pliku i drag-and-drop:
https://github.com/DamRsn/NeuralNote . Dokumentacja obecnej gałęzi nie zastępuje
odczytu ustawień zainstalowanej wersji; zachowania MIDI-through 2.1.0 nie zweryfikowano.
