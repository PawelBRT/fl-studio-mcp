# Decyzje produkcyjne: od briefu do sprawdzonego odsłuchu

Status: ogólny przewodnik i specyfikacja jakości, nie raport gotowych funkcji MCP.
Procedury poniżej są propozycją inżynierską/muzyczną. Model ma wykonać obsługiwane
etapy i wskazać brakujący dowód, zamiast ogłaszać profesjonalny wynik na podstawie
samego statusu completed.

## 1. Oddziel trzy rodzaje wiedzy

- Teoria i warsztat: interwały, akordy, prowadzenie głosów, rytm, instrumentacja,
  synteza, aranżacja, miks. Wspólne dla wszystkich projektów.
- Przykład/referencja: konkretny plik, wersja, pełny hash, narzędzie i parametry
  pomiaru, mapa fraz i niepewności. To opis nagrania, nie uniwersalny przepis.
- Brief/profil: cel utworu oraz świadome preferencje użytkownika. Potwierdź zakres;
  wcześniejszy eksperyment stylistyczny nie jest ulubionym gatunkiem.

Aranżację można wzorować na funkcjach sekcji referencji: napięciu, liczbie warstw,
relacji wokal–instrumenty, długości fraz. Proporcje trzeba dopasować do nowej melodii
i tekstu. Nie przenoś automatycznie wszystkich taktów z jednego utworu.

## 2. Zbuduj harmonię, która wspiera melodię

Notacja implementacji: nazwy międzynarodowe B/Bb (polskie H/B), MIDI C4=60.
Interwał licz jako różnicę numerów MIDI; wyświetlana oktawa FL może mieć inną etykietę.

| Akord | Półtony od prymy | Przykład C |
|---|---|---|
| dur | 0, 4, 7 | C E G |
| moll | 0, 3, 7 | C Eb G |
| zmniejszony | 0, 3, 6 | C Eb Gb |
| sus2 / sus4 | 0, 2, 7 / 0, 5, 7 | C D G / C F G |
| maj7 / m7 / 7 | 0,4,7,11 / 0,3,7,10 / 0,4,7,10 | C E G B / C Eb G Bb / C E G Bb |

1. Ustal melodię lub motyw i jej długie/akcentowane nuty. Rozpoznanie tonacji
   daje kandydatów, a nie obowiązek użycia wszystkich akordów z jednej skali.
2. Zaproponuj 2–3 progresje z funkcją napięcia/rozwiązania i rytmem harmonicznym.
   Gdy wokal już istnieje, zacznij od jego istotnych nut w czasie każdego akordu.
3. Dźwięki przejściowe, opóźnienia i chromatyka są dopuszczalne. Zgodność nie
   oznacza wymuszania każdej nuty melodii jako składnika aktualnego trójdźwięku.
4. Rozpisz konkretne głosy i rejestry. Am A3–C4–E4 → F A3–C4–F4 zachowuje A/C
   i przesuwa jeden głos o półton. To przykład oszczędnego ruchu, nie jedyny wariant.
5. Przewroty zmieniają najniższy dźwięk akordu; układ otwarty/zamknięty zmienia
   rozstaw głosów. Rozstaw wybierz do rejestru i barwy; nie wymuszaj zawsze ciasnego padu.
6. Bas może grać prymę, przewrót, pedał lub przejście. Sprawdź jego relację ze
   stopą i wokalem. „W tej samej tonacji” nie gwarantuje dobrego połączenia.
7. Sprawdź monofonię instrumentu, transpozycję presetu, zakres i polifonię przed
   renderem. Akord na monofonicznym basie nie jest testem poprawnego padu akordowego.

Źródło podstaw akordów i dalszych lekcji (przewroty/voicing):
[Ableton Learning Music](https://learningmusic.ableton.com/chords/chords.html).
Przykłady liczbowe wyżej są własnymi przykładami teorii do odtworzenia w MIDI.

## 3. Osadź wokal jako frazę, nie dowolny wycinek

Ten etap jest wymagany przed powielaniem wokalu w całej aranżacji.

1. Zidentyfikuj dokładną wersję źródła i stemów. Nazwa utworu nie dowodzi, że
   dwa pliki pochodzą z tej samej generacji, mają to samo tempo lub strojenie.
2. Odsłuchaj pełne zdanie muzyczne. Oznacz jego początek, przedtakt, sylabę
   akcentowaną, koniec i wybrzmienie. Początek pliku nie musi być początkiem taktu.
3. Wyznacz kilka odpowiadających sobie punktów rytmicznych: na początku,
   w środku i na końcu frazy. Jednakowe przesunięcie sugeruje błąd pozycji;
   narastający błąd sugeruje różne tempo; zmienny błąd wymaga lokalnego warpowania.
4. Dla stałego tempa mapa startowa to:
   `t_cel = kotwica_cel + (t_źródło - kotwica_źródło) * BPM_źródło / BPM_cel`.
   To obliczenie mapy, nie wykonanie stretchu. Dla zmiennego tempa potrzebna jest
   mapa wielu kotwic. Nie wyrównuj każdej sylaby sztywno do siatki.
5. Dopasuj melodię wokalu do przebiegu akordów, a nie tylko do globalnej tonacji.
   Rozważ zmianę harmonizacji albo fragmentu przed agresywną korekcją wysokości.
6. Oddziel rozciąganie czasu od transpozycji. Po obróbce sprawdź formanty,
   spółgłoski i sybilanty. Cięcia i łagodne fades umieszczaj z uwzględnieniem frazy;
   nie ucinaj oddechu ani końca słowa wyłącznie po to, żeby uzyskać pełny takt.
7. Wycisz oryginalny miks i niepotrzebne kopie wokalu. Sprawdź przesłuch basu,
   akordów i perkusji w stemie oraz niezamierzone nakładanie klipów.
8. Wyrenderuj krótki fragment „wokal + nowa harmonia + rytm” i odsłuchaj w
   kontekście. Dopiero potem wykonuj pełną aranżację. Zapisz kotwice i parametry.

FL ma narzędzia do stretchu/pitch/formantów, ale ich obecność w programie nie
oznacza automatycznego sterowania przez nasz MCP. Sprawdź wykonawcę i weryfikację.
Źródło: [Image-Line — Stretch / Pitch](https://www.image-line.com/fl-studio-learning/fl-studio-online-manual/html/plugins/editortool_stretch.htm).

## 4. Bramka jakości przed przejściem dalej

| Etap | Wymagany dowód | Co nie wystarcza |
|---|---|---|
| analiza | plik/metoda, kotwice, niepewność | sama etykieta BPM/key |
| harmonia | nuty i głosy, relacja do melodii, odsłuch | nazwa progresji lub Camelot |
| brzmienie | właściwy preset, zakres/polifonia, krótki render | obecność syntezatora |
| wokal | fraza, timing w kilku punktach, zgodność harmoniczna | klip w „dobrym” takcie |
| aranżacja | czytelne funkcje sekcji, kontrasty, kontrola powtórzeń | liczba klipów i długość FLP |
| miks/master | odsłuch A/B, pomiary, brak niezamierzonych artefaktów | tylko LUFS lub widmo |

Nie zakładaj, że teoria wybiera jedyną poprawną muzykę. Zapisuj warianty i powód
wyboru. Render bez odsłuchu jest artefaktem do oceny, a nie gotowym sukcesem.

## 5. Od przewodnika do egzekwowanego workflow

Docelowa aplikacja powinna przechowywać manifest projektu: brief i jego wersję,
pliki i pełne hashe, mapę tempa/tonacji z niepewnością, siatkę akordów i fraz,
role instrumentów, parametry przetwarzania oraz dowody testów. Krytyczne etapy
muszą być kontrolowane kodem (preflight i raport), bo samo przeczytanie Markdown
nie powstrzyma modelu przed błędnym dopasowaniem wokalu. Ten manifest i wszystkie
automatyczne bramki są planem rozwoju, nie obecną funkcją `arrangement_build`.
