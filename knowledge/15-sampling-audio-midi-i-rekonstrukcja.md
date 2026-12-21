# Sampling, audio, MIDI i rekonstrukcja

## Sampling a synteza

Sampler odtwarza nagrany fragment, syntezator wytwarza go przez algorytm.
Można zsamplować syntezator, zbudować instrument multisamplowany albo przetworzyć
audio w wavetable. W gotowym miksie granice tych kategorii mogą być niesłyszalne.
Do rekonstrukcji wybierz drogę, która zachowuje potrzebną funkcję muzyczną.

## Dobry wycinek

Ustal transient/frazę, rzeczywisty początek (cisza w pliku nie jest taktem 1),
wybrzmienie i rolę. Kick ucięty przed końcem ogona może trzasnąć lub stracić dół.
Crossing w okolicy zera i krótkie fades pomagają; każde ucho i długość materiału
wymagają sprawdzenia. Zbyt długi fade-in usuwa atak. Zachowaj oryginał i metadane.

`slice_wav` służy dokładnemu wycinaniu. `audio_prepare` tworzy nowy 24-bit WAV
z fragmentu do 120 s, zmienia stałe tempo bez zamierzonej transpozycji i dodaje
fades. Wynik zawiera hashe, metodę i kontrolę długości. To nie jest automatyczny
warp zmiennego tempa ani dowód braku słyszalnych artefaktów.

Źródło mechanizmu: [FFmpeg atempo i afade](https://ffmpeg.org/ffmpeg-filters.html#atempo).
Tool używa istniejącego FFmpeg, nie instaluje aplikacji. Raportowane BPM wejścia
pochodzi od wywołującego; zmierz je przed przetwarzaniem.

## Tempo i wysokość

- Zmiana szybkości odtwarzania bez kompensacji zmienia czas i wysokość razem.
- Time stretch zachowuje zamierzoną wysokość przy zmianie czasu, lecz może tworzyć artefakty.
- Pitch shift zmienia wysokość; zachowanie formantów jest osobną decyzją.
- Przy stałym tempie długość po przetworzeniu = długość wejścia × BPM źródła / BPM celu.
- Przy dryfie potrzebna jest mapa kotwic i lokalne rozciąganie, nie jeden współczynnik.

Źródło FL: [Image-Line Stretch/Pitch](https://www.image-line.com/fl-studio-learning/fl-studio-online-manual/html/plugins/editortool_stretch.htm).

## Audio → nuty

Odróżniaj transkrypcję monofoniczną, pojedynczego instrumentu polifonicznego,
perkusji oraz pełnego miksu. Zestawienie ich pod hasłem „audio-to-MIDI” ukrywa
różne poziomy trudności. Najpierw wybierz lub wyodrębnij potrzebną partię, potem
transkrybuj i porównaj rytm/nuty. Przesłuchy stemów mogą dawać fałszywe nuty.

PostFader wystawia `audio_transcribe_melody` dla monofonicznego audio.
Kandydat dodatkowy: [Spotify Basic Pitch](https://github.com/spotify/basic-pitch).
Autorzy opisują transkrypcję polifoniczną, najlepiej jednego instrumentu naraz.
Nie jest to rozpoznawanie oryginalnych presetów. Nie jest zainstalowany w naszym
runtime 3.13; deklarowana zgodność środowiska wymaga osobnego workera, nie
instalowania pakietów w ciemno do działającego PostFadera.

## Kick i bas

Sprawdź najpierw role: długość niskiego ogona kicka, atak basu, nakładanie nut,
pitch envelope i przebieg fazy. Bas po kicku/offbeat jest wariantem aranżacji,
nie uniwersalną zasadą. Ducking może działać także przy nutach zaczynających się
wspólnie ze stopą. Dobierz czas powrotu do obwiedni i rytmu, nie nazwy artysty.

Dla cytowanej techniki producenta zapisz dokładny tutorial i timestamp, typ
utworu, parametry oraz sytuacje, w których technika nie działa. Pomiar szczytów
i porównanie przy wyrównanej głośności sprawdzają inną rzecz niż sam rysunek fali.
Jeśli użytkownik nie pamięta nazwiska, zapisuj kandydatów jako niepotwierdzonych;
nie przypisuj mu źródła na podstawie podobnego opisu porady.

## Warunek ukończenia rekonstrukcji

Tempo/frazy, rytm, głosy MIDI, artykulacja, rejestr i routing są sprawdzane osobno.
Podobieństwo barwy oceniaj na identycznej frazie, w solo i w miksie. Oryginalny
preset nie jest konieczny do podobnej funkcji brzmienia, ale nie nazywaj dowolnej
imitacji wiernym odtworzeniem bez porównania. Raport zawiera zakres zgodności.
