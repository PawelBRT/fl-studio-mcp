# Ćwiczenie 01 — osiem taktów: harmonia, motyw i dwa basy

Autorski przykład edukacyjny, 19.10.2026. Nie transkrypcja ani melodia któregoś
z analizowanych artystów. Powiązanie: T01, T02, T03, T06 z rozdziału 20.
Materiał do realizacji i odsłuchu; nie przetestowany plik FLP/preset.

## Jednostki i założenia

136 BPM, 4/4, osiem taktów = 32 ćwierćnuty = ok. 14,12 s. `start_beats`
liczymy od zera, jednostką jest ćwierćnuta. Numery MIDI są rozstrzygające,
ponieważ FL i inne aplikacje mogą inaczej opisywać oktawy: MIDI 60 to środkowe C.
Velocity w tym przykładzie ma skalę MIDI 1–127; adapter może wymagać innej skali.
Nie wysyłaj tych liczb bez odczytania właściwego kontraktu.

## Akordy i prowadzenie głosów

| Takty | Początek w beatach | Długość | Akord | Numery MIDI |
|---|---:|---:|---|---|
| 1–2 | 0 | 8 | Am | 57, 60, 64 |
| 3–4 | 8 | 8 | F/A | 57, 60, 65 |
| 5–6 | 16 | 8 | C/G | 55, 60, 64 |
| 7–8 | 24 | 8 | G | 55, 59, 62 |

Pad może trzymać każdy akord np. 7,75 beata, velocity 72; porównaj z pełnym
legato i dopasuj release. Bass gra prymy A–F–C–G, więc po dodaniu basu nazwa
całego współbrzmienia nie musi wskazywać przewrotu samej partii padu.

Wariant do porównania: te same akordy w pozycji zasadniczej, w podobnym rejestrze,
bez zmiany rytmu. Najpierw oceń ruch najwyższego głosu, następnie całą harmonię.

## Oryginalny motyw i jego odpowiedź

| Takt | Zdarzenia: start globalny / MIDI / długość w beatach |
|---|---|
| 1 | 0 / 76 / 1; 1,5 / 72 / 0,5 |
| 2 | 4 / 71 / 0,5; 4,5 / 72 / 0,5; 5 / 69 / 1 |
| 3 | 8 / 69 / 1; 9,5 / 72 / 0,5 |
| 4 | 12 / 76 / 0,5; 12,5 / 77 / 0,5; 13 / 72 / 1 |
| 5 | 16 / 67 / 1; 17,5 / 76 / 0,5 |
| 6 | 20 / 74 / 0,5; 20,5 / 76 / 0,5; 21 / 72 / 1 |
| 7 | 24 / 74 / 1; 25,5 / 71 / 0,5 |
| 8 | 28 / 69 / 0,5; 28,5 / 71 / 0,5; 29 / 67 / 1 |

Velocity startowe 88. Pozostaw zapisane pauzy. B nad Am, E nad F, D nad C
i A nad G są tutaj świadomymi krótkimi napięciami/przejściami — sprawdź je
odsłuchem, nie usuwaj automatycznie dlatego, że nie należą do trójdźwięku.
Fraza kończy się na G w akordzie G; powrót do Am rozpoczyna kolejny cykl.
To nie pełna kadencja rozwiązana na tonice na końcu ósmego taktu.

## Kick i bas A/B

Kick: na startach 0, 1, 2, 3 każdego taktu. Jedna dobrana próbka, stały poziom.
MIDI mapowania perkusji nie zakładamy: w Channel Rack kick może być osobnym
Samplerem, a nie GM note 36 w instrumencie perkusyjnym.

Prymy basu na kolejne pary taktów: **45, 41, 36, 43** (A, F, C, G).

- **A — offbeat:** w każdym takcie starty lokalne 0,5; 1,5; 2,5; 3,5,
  długość 0,35 beata, velocity 90. Łącznie 32 nuty przez osiem taktów.
- **B — rolling:** starty lokalne 0,5; 0,75; 1,5; 1,75; 2,5; 2,75; 3,5; 3,75,
  długość 0,18 beata; velocity 90/68 naprzemiennie. Łącznie 64 nuty.

Wybierz wariant w kontekście kicka. Różna liczba nut zmienia energię i poziom,
więc porównanie wymaga wyrównania głośności. Te czasy nut nie uwzględniają
jeszcze release presetu; ustawienie długości MIDI nie gwarantuje ciszy audio.

## Kolejność wykonania przez model

Odczytaj projekt i tożsamość celów. Na kopii przygotuj osobne patterny/role,
zachowaj własne numery przydzielone przez aktualną sesję. Nie zakładaj FLEX na
kanale 5 ani pustych insertów. Odczytaj schemat narzędzia nut/patternów.
Wprowadź akordy, motyw i jeden wariant basu; odczytaj nuty. Zapisz drugą wersję
basu jako niezależny materiał, nie nałożony jednocześnie na A.

Paleta początkowa: neutralne piano/pad, prosty mono bass, krótki lead.
Nie wybieraj pierwszego presetu FLEX bez uzasadnienia. Dopiero po ocenie muzyki
zastosuj T13. Odtwarzaj osobno A/B, zachowując ten sam kick i poziom porównania.

## Kryteria zakończenia ćwiczenia

Dokładne początki/długości/wysokości odczytane; role mają właściwy routing;
żadna wersja basu nie gra przypadkiem równolegle. Zapisano wersję i porównano
FLP w obsługiwanym zakresie. Dołączono odsłuch i osobną ocenę: czy motyw,
harmonia, pauzy i relacja stopy z basem działają. Bez odsłuchu status to
„przygotowano dane”, nie „profesjonalny utwór ukończony”.
