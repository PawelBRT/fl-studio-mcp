# Pokrycie Gophera vs most MIDI (2026-11-14)

Dowod: test na zywo (scratch project, FL 2026), `gopher_ask` + niezalezne odczyty `fl_state`. To nie jest odsluch.
Uzyto 9 zapytan `ask` (limit 22); przebieg zatrzymany na sondzie 9 (oczekujace zatwierdzenie).
Odpowiedzi Gophera sa po polsku (panel), identyfikatory po angielsku.

## Tabela

| # | Sonda | Tryb | Werdykt | Niezalezny dowod (fl_state) |
|---|---|---|---|---|
| 1 | lista narzedzi | question | odpowiedz | patrz nizej |
| 2 | Fruity Reeverb 2 na mixer 10 slot 1 | action | dziala + zweryfikowane | `mixer_track 10`: plugins[0] = Fruity Reeverb 2 (slot 0, 15 param.) |
| 3 | route 'MCP Sytrus test' -> mixer 10 | action | dziala + zweryfikowane | channels[5].mixer_track 0 -> 10 |
| 4 | nuty C5 E5 G5 C6 w patternie 1 | action | odmowa (instrukcja reczna) | patterns: 0 patternow po zapytaniu; sequencer kanalu 5 pusty; piano_roll_target bez zmian |
| 5 | kick 1/5/9/13 na '808 Kick' | action | dziala + zweryfikowane | sequencer pattern 1 ch 0: cells true na 0,4,8,12; pattern 1 powstal (length 16) |
| 6 | pattern 1 na playlist track 1, bary 1-5 | action | odmowa (instrukcja reczna) | project song_length_ms 0; playlist nie pokazuje klipow (odczyt tylko listy sciezek) |
| 7 | automation clip volume mixer 10 | action | odmowa (instrukcja reczna) | channel_count nadal 6 (brak kanalu automatyzacji) |
| 8 | marker 'Drop' w barze 5 | action | odmowa (instrukcja reczna) | selection bez zmian; brak odczytu markerow |
| 9 | next preset na FLEX '808 Astronomic' | action | wymaga zatwierdzenia w panelu | current_preset przed i po: "808 Astronomic", index 0 (bez zmiany) |
| 10-14 | nie wykonane (zatrzymanie po sondzie 9) | | pominiete | |

## Lista narzedzi Gophera (sonda 1, wg niego samego, niezaufane)

- Odczyt: tempo, kanaly Channel Rack (nazwy, wtyczki), nazwy sciezek playlisty, migawka sesji (tempo, kanaly, pluginy, mikser).
- Okna: pokaz/ukryj Mixer, Channel Rack, Playlist, Piano Roll; otwarcie Piano Roll kanalu; podswietlanie elementow UI.
- Kanaly: dodawanie instrumentow, usuwanie kanalow, przypisanie do sciezek miksera, ustawianie patternu w step sequencerze, zaznaczanie/solo, kwantyzacja nut kanalu.
- Mikser: glosnosc i pan, mute/solo, reset sciezek, routing miedzy sciezkami.
- Pluginy: dodawanie/usuwanie w insertach miksera, odczyt i zmiana parametrow.
- Organizacja: nazwy i kolory kanalow, sciezek miksera, sciezek playlisty.
- Transport: start/stop, tempo.
- Piano Roll: zapis i uruchamianie skryptow Piano Roll/MIDI (VFX Script).
Brak na liscie: klipy playlisty, automatyzacja, markery, nuty wprost, zapis/render/otwarcie projektu (sonda 13 niewykonana).
Wynik sond 4, 6, 7, 8 (odmowa) potwierdza te luki.

## Luki mostu MIDI zamykane przez Gophera

- Ladowanie generatorow (wczesniej: Sytrus dodany przez action mode, potwierdzone `channels`): TAK.
- Ladowanie efektow do slotu miksera: TAK (sonda 2, zweryfikowane).
- Routing kanalu do miksera: TAK (sonda 3; most MIDI ma tez `channel.route_to_mixer`).
- Step sequencer: TAK (sonda 5; most ma `sequencer.set`). Efekt uboczny: Gopher sam utworzyl pattern 1.
- Nuty w piano rollu, klipy playlisty, klipy automatyzacji, markery: NIE (odmowa, tylko instrukcja reczna).
- Probka (sampler): nie sprawdzone (sonda 10 pominieta).
- Preset: nie rozstrzygniete (prosba o zatwierdzenie).

## Czego nie dalo sie zweryfikowac naszymi odczytami

- Tresc nut: `patterns` podaje tylko istnienie i dlugosc, `sequencer` tylko siatke krokow; brak odczytu nut piano rolla (tu i tak brak nut).
- Klipy playlisty: `fl_state playlist` zwraca tylko liste sciezek; brak odczytu klipow. Proxy: `song_length_ms`.
- Markery: brak zakresu odczytu.
- Klipy automatyzacji: tylko posrednio (liczba kanalow).

## Zatwierdzenia

Sonda 9: `status awaiting_approval`, przyciski Approve/Deny, tekst "Allow review of project state?". Dwa `reply` (wait_s 20) bez zmiany: zatrzymano zgodnie z regulami. Sondy 2-8 nie wymagaly zatwierdzenia. Wniosek: zatwierdzenie dotyczy "przegladu stanu projektu", wiec Gopher zada zgody na odczyt przy pierwszej takiej potrzebie, nie na sama zmiane.

## Czasy

Zapytania 1-8 konczyly sie w ok. 18-24 s od `sent_at` do kolejnego (w tym odczyty fl_state), `completion_basis` stable_text, bez `progress_seen`.

## Stan koncowy sceny

- Kanaly (6): 808 Kick, 808 Clap, 808 HiHat, 808 Snare, 808 Astronomic (FLEX), MCP Sytrus test (mixer 10).
- Patterny: 1 (Pattern 1, dlugosc 16, utworzony przez Gophera w sondzie 5).
- Mixer 10 ma Fruity Reeverb 2 w slocie 0; mixer_track_count 18.
- Tempo 130, unsaved_changes 1, undo_history_count 5.
- Zapytanie 572a625cf901 nadal `awaiting_approval`: blokuje kolejne `ask` do decyzji wlasciciela (Approve/Deny w panelu), potem `reply`/`resolve`.

---

## Uzupełnienie, 14.11.2026 późnym wieczorem (Claude Code)

- Pierwsza prośba o zgodę („Allow review of project state?”) wygasła sama po
  kilkunastu minutach: Gopher odpowiedział „Timed out: no action was taken”.
  Ponowiona prośba o następny preset FLEX-a skończyła się odmową z instrukcją
  ręczną. Preset zmieniamy przez MIDI (`plugin.select_preset`, dowód na żywo).
- **Automatyczne zatwierdzanie działa na żywo.** Właściciel wyraził zgodę 14.11;
  przełącznik `state/gopher/policy.json` włączony. Pytanie o stan projektu
  wywołało prośbę o zgodę, akcja `gopher_ask approve` nacisnęła „Approve”
  przez InvokePattern i Gopher dokończył odpowiedź (zgodną z odczytem MIDI:
  Fruity Reeverb 2 na ścieżce 10, kanał „MCP Sytrus test” skierowany na nią).
  Dowód: `raw/gopher-session2-20261114.json`.
- Gopher o sobie: nie ma ustawienia „zawsze zezwalaj”; nie zapisuje projektu,
  nie renderuje, nie otwiera plików; dodaje i usuwa efekty miksera; nie zmienia
  kolejności slotów, nie klonuje i nie usuwa patternów. To jego deklaracje,
  niesprawdzone poza punktami z tabeli wyżej.
- Niewykonane z pierwotnej listy: ładowanie próbki do nowego samplera,
  usunięcie kanału, zmiana tempa przez Gophera.
