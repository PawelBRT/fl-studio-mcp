# Podstawy warsztatu: rytm, harmonia, brzmienie, miks

Uzupełnienie rozdziałów tematycznych, do nauki i do planowania przez model.
Przykłady są własnymi ćwiczeniami, nie transkrypcjami utworów komercyjnych.

## Rytm i czas

Tempo opisuje tempo pulsu, metrum jego grupowanie. BPM i metrum nie są tym
samym. W 4/4 ćwierćnuta trwa 60/BPM sekund; szesnastka jedną czwartą tej wartości.
Przy 120 BPM daje to 0,5 s i 0,125 s. Dla 6/8 określ, czy BPM oznacza ósemkę,
ćwierćnutę czy ćwierćnutę z kropką, zanim przeliczysz MIDI i audio.

Synkopa akcentuje słabszą część pulsu. Swing przesuwa wybrane podziały; nie jest
po prostu losowym przesuwaniem wszystkich nut. Mikro-timing i velocity powinny
zachowywać relację ról: bas, kick, werbel/clap, haty i perkusjonalia.
Przedtakt należy do frazy, choć zaczyna się przed jej mocną „jedynką”.

Ćwiczenie: 4 takty kicka na ćwierćnutach, clap na 2 i 4, hat poza ćwierćnutą.
Dodaj bas najpierw poza stopą, potem z jedną nutą wspólną ze stopą. Porównaj
krótszy gate i ducking. Oceń groove i czytelność, nie liczbę warstw.

## Harmonia i głosy

Interwał to relacja wysokości, skala to materiał dźwiękowy, tonacja to układ
odniesień wokół centrum, a akord to współbrzmienie. Skala nie rozwiązuje całej
harmonizacji. Melodia może zawierać przejścia, opóźnienia i nuty spoza skali.

Trójdźwięki i septymy są w rozdziałach 02/11. Rozszerzenia (9, 11, 13) wybieraj
do melodii i rejestru. Nie dodawaj wszystkich możliwych rozszerzeń jednocześnie.
Gęste interwały w niskim rejestrze bywają mniej czytelne przez oddziaływanie
składowych; wyższe głosy i pomijanie nieistotnych dublowań są opcjami aranżacji.

Ćwiczenie Am–F–C–G:
- wariant A: każdy akord w pozycji zasadniczej;
- wariant B: zachowane wspólne nuty, najmniejszy ruch pozostałych głosów;
- wariant C: nowa melodia górnego głosu i bas jako osobna linia.

Zapisz konkretne nuty, nie same symbole. Użyj polifonicznego instrumentu i tej
samej dynamiki. Wybierz wariant dla wokalu/tematu, nie na podstawie „popularności
progresji”. Harmonizację można też zacząć od melodii i dopiero dobrać akordy.

## Motyw i forma

Motyw może być rytmiczny, melodyczny albo barwowy. Powtórzenie buduje rozpoznawalność;
wariacja i kontrast nadają kierunek. Każda sekcja nie musi dostawać nowej melodii.
Ruch przez filtr, rejestr, pauzę, instrumentację albo długość nut może wystarczyć.
Sekcje 8/16/32 taktów są konwencją, a nie prawem obejmującym każdą muzykę.

Ćwiczenie: z pętli 8 taktów przygotuj trzy sekcje, zachowując te same partie,
ale zmieniając gęstość i rolę elementu prowadzącego. Potem dodaj jeden kontrast
harmoniczny. Sprawdź, czy słuchacz rozpoznaje powrót, a nie tylko nową głośność.

## Synteza i artykulacja

- Subtraktywna: źródło harmonicznych → filtr → obwiednie/modulacja.
- FM: modulacja częstotliwości daje strukturę składowych zależną od częstotliwości
  i intensywności. Może być harmoniczna albo metaliczna; sama nazwa „FM” nie wybiera barwy.
- Wavetable: wybór i ruch między przebiegami. Ruch tabeli nie zastępuje obwiedni nuty.
- Addytywna/resynteza: budowanie lub przybliżanie składowych; wynik nadal zależy od analizy.
- Sampling/granular: odtwarzanie lub przebudowa fragmentów audio z własną artykulacją.

Attack/decay/sustain/release amplitudy i filtra to osobne parametry. Gate MIDI,
release i pogłos wspólnie wyznaczają realną długość. Unison i detune zwiększają
gęstość, ale mogą osłabić rdzeń mono. Sprawdź fazę i odsłuch w miksie.

## Poziom, częstotliwość i dynamika

Dla amplitudy relacja dB = 20 log10(A2/A1); dla mocy = 10 log10(P2/P1).
Podwojenie amplitudy to około +6 dB, nie uniwersalne „dwa razy głośniej”.
RMS, peak, true peak, LUFS i LRA mierzą różne własności. Nie zamieniaj ich nazw.

Maskowanie zależy od częstotliwości, czasu, poziomu i materiału. Przed EQ sprawdź
aranżację, oktawę, obwiednię i poziom. Kompresja zmienia dynamikę; sidechain
uzależnia sterowanie od innego sygnału. Czas duckingu wynika z rytmu i obwiedni,
nie obowiązkowej wartości przypisanej całemu gatunkowi.

Korelacja stereo nie jest jedyną oceną przestrzeni. Nasz analyzer struktury
od wersji streamującej uśrednia moc kanałów, żeby nie mylić przeciwfazy z ciszą;
nie zastępuje to kontroli zgodności mono.

## Cyfrowe audio i dostawa

Sample rate określa liczbę próbek na sekundę; bit depth dotyczy reprezentacji
amplitudy. MP3/AAC są kodekami stratnymi, więc nie odzyskasz danych źródłowych
przez zapis takiego pliku jako WAV. Do kolejnych etapów pracy preferuj możliwie
dobre źródło i ogranicz powtarzane stratne kodowanie.

Każdą publikację przygotuj według wymagań odbiorcy. Dither rozważ przy redukcji
rozdzielczości do formatu stałoprzecinkowego; nie dodawaj go ponownie na każdym
pośrednim renderze. Pomiary mastera uzupełnij odsłuchem początku/końca, przejść,
wybrzmień i pliku po eksporcie. Zapisz wersję projektu oraz zależne sample.

## Jak model ma się uczyć z pracy

Każdy eksperyment: hipoteza → wariant A/B → te same warunki odsłuchu → pomiar
→ decyzja i zakres. Zapisuj również porażki i ich przyczynę. Uwagi „za ostro”,
„za późno wokal” czy „za długi kick” łącz z fragmentem i parametrami. Wniosek
z jednego miksu nie jest regułą obowiązującą wszystkich użytkowników.
