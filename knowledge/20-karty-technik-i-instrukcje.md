# Karty technik produkcyjnych — instrukcje i sugestie

Wersja 1.0, 19.10.2026. Synteza 13 analiz czatów.
Wszystkie poniższe kroki i wartości są naszymi ćwiczeniami/adaptacjami, nie
oryginalnymi presetami artystów. Pochodzenie przypisań opisuje rozdział 22.
Każda karta ma wariant i kryterium oceny; nie obowiązuje w każdym utworze.
Stan wykonania przez MCP ustala się oddzielnie dla aktualnej instalacji.

## T01 — Kompozycja przed presetem: harmonia i motyw

**Kiedy:** utwór ma efektowne barwy, ale brak zapamiętywalnej idei. Trop:
Guetta (kompozycja), Ottaviani (melodia), Armin (temat i wariacje).

1. Zapisz 4–8 taktów na neutralnym pianinie lub prostym syntezatorze.
2. Wybierz centrum tonalne; nazwij akordy i przypisz ich czas trwania.
3. Ułóż jeden motyw z pauzami. Zapisz nuty akordowe, przejściowe i celowe napięcia.
4. Dopiero po ocenie frazy wypróbuj dwie barwy na identycznym MIDI.

**Przykład:** Am–F–C–G, po dwa takty, przewroty i konkretne MIDI w
[ćwiczeniu 01](przyklady/01-harmonia-i-groove.md). Wariant: ten sam bas A jako
pedal point przez dwa akordy — sprawdź nową funkcję współbrzmień.
**Ocena:** motyw daje się rozpoznać bez delay/reverb. Sprawdź zakończenie frazy
i każdą długą nutę nad zmianą akordu. `harmony_review` wskazuje miejsca do
oceny, nie rozstrzyga automatycznie dysonansu ani jakości kompozycji.

## T02 — Pytanie–odpowiedź i niezależna kontrmelodia

**Kiedy:** lead i arp walczą o uwagę lub drugi drop kopiuje pierwszy.
Trop: tematy oficjalnego kursu Ottavianiego, aranżacyjny research Armina.

1. Podziel osiem taktów na dwie frazy. Pierwsza stawia pytanie, druga zmienia
   zakończenie lub rytm i daje rozpoznawalny punkt dojścia.
2. Kontrmelodię umieść najpierw tylko w pauzach leadu, z innym rejestrem/atakiem.
3. W wariancie B pozostaw nuty tematu, a zmień rytm odpowiedzi.
4. Porównaj temat sam, odpowiedź samą i ich sumę; ogranicz zbędne zdwojenia.

**Ocena:** słychać jeden główny głos. Nowa linia wnosi funkcję, a nie tylko
głośność. Przy polifonii sprawdź nakładanie release i delay, nie same początki nut.

## T03 — Kick i bas: rytm, obwiednia, dopiero potem procesory

**Kiedy:** dół jest zamazany albo pompowanie odbiera stopie siłę.
Trop: research Guetty, Armina i Ottavianiego; ogólna praktyka produkcyjna.

1. Odsłuchaj kick z basem na kilku wysokościach. Zmierz/obejrzyj ogon stopy.
2. Zrób wariant offbeat i wariant gęstszy na tych samych nutach akordowych.
3. Porównaj krótszy release z przesunięciem nut. Nie ruszaj równocześnie EQ,
   presetów, rytmu i poziomów — utracisz informację, co pomogło.
4. Jeżeli nadal potrzebne, dodaj ducking. Ustal, czy wyzwala go rzeczywisty kick,
   czy niesłyszalny ghost trigger. Zachowanie w przerwie stopy będzie inne.
5. W FL: prawidłowa wysyłka sidechain → Fruity Limiter COMP → właściwe wejście.
   Sam routing bez wyboru detektora nie dowodzi działającego duckingu.

**Przykład:** przy 136 BPM ćwierćnuta trwa ok. 441,18 ms, ósemka 220,59 ms.
To odniesienie czasu, nie automatyczny release kompresora. Porównuj mono,
transjent i sumę w pełnym miksie. Nie wymagaj zgodnej fazy przez całą linię
zmieniającego wysokość basu ani strojenia każdego kicka do toniki.

## T04 — Breakbeat z zachowaniem charakteru

**Kiedy:** jungle/DnB, rave albo cicha warstwa breaku pod techno.
Trop: DJ Hype, sampling Howletta; nasze ćwiczenie.

1. Zidentyfikuj transjenty, oryginalne tempo, pierwszy downbeat i ghost notes.
2. Zachowaj oryginał. W kopii Slicex/Fruity Slicer lub przygotowanym audio
   nazwij cięcia KICK, SNARE, HAT, GHOST, nie tylko 001–016.
3. Stwórz dwa takty A/B. B ma jedną zmienioną odpowiedź werbla lub akcent.
4. Nie kwantyzuj automatycznie wszystkich cięć. Najpierw porównaj ich timing.
5. Jeżeli dodajesz nowy sub/kick, ogranicz konkurujący dół breaku i sprawdź sumę.

**Ocena:** brak trzasków na granicach; czytelny główny werbel; ghost notes
pozostają cichsze; rytm działa w tempie docelowym. Jeden globalny stretch nie
naprawia zmiennego tempa i rozjechanych transjentów. MCP `slice_wav` nie jest
automatycznie detektorem uderzeń ani sterownikiem regionów Slicex.

## T05 — Reverse/womp bass jako eksperyment brzmieniowy

**Kiedy:** rytmiczne „zasysanie” w tech-trance zamiast kolejnego długiego subu.
Trop: Picotto mówi o reverse bass w „Lizard”; poniższa synteza jest nasza.

1. Przygotuj krótki saw/pulse z filtrem i lekkim nasyceniem.
2. Wariant A: wyrenderuj własną nutę, odwróć WAV, ukształtuj końce.
3. Wariant B: zrób narastanie głośności/filtra w syntezatorze bez reverse audio.
4. Wstaw między uderzenia stopy i dopasuj do prawdziwego ogona kicka.
5. Przetestuj dwie nuty oddalone o kilka półtonów — transpozycja sampla może
   zmieniać długość; stretch i pitch to odrębne decyzje.

**Ocena:** efekt narastania jest słyszalny, końce nie klikają, kick nadal ma
atak. Odwrócenie próbki nie jest dowodem odtworzenia oryginalnego instrumentu.

## T06 — Warstwowanie według funkcji

**Kiedy:** lead potrzebuje ataku, ciała lub przestrzeni, a nie kolejnej kopii.
Trop: Ottaviani/Armin; funkcjonalna adaptacja.

1. Wybierz jedną podstawową barwę. Nazwij brak: atak, ciało, szerokość lub odpowiedź.
2. Dodaj tylko warstwę uzupełniającą brak. Wariant A pozostaje bez niej.
3. Ustal rejestr, obwiednię, szerokość i poziom każdej roli. Sub nie musi
   dziedziczyć stereo z leada; warstwa width nie musi grać nisko.
4. Testuj sumę mono oraz wyciszanie każdej warstwy przy porównywalnej głośności.

**Ocena:** potrafisz uzasadnić każdą warstwę. Jeśli różnicę daje tylko wzrost
poziomu, popraw barwę bazową. Dwie niezależne melodie to T02, nie zwykły layering.

## T07 — Resampling własnego materiału

**Kiedy:** chcemy własnego brzmienia zamiast fabrycznej pętli.
Trop: bezpośredni wywiad Bangaltera o przetwarzaniu/bounce, research Daft Punk,
Howletta i Bicep. Nie odtwarzamy sprzętowej sesji 1:1.

1. Nagraj dwutaktowe własne akordy, riff lub perkusję. Zapisz źródłowe MIDI/preset.
2. Zrób trzy wydruki: dry, filtr+phaser, filtr+saturacja. Wyrównaj głośność porównania.
3. Wybierz interesujący fragment i zagraj nim nowy rytm. Zachowaj mapę cięć.
4. Drugi przebieg może być przetworzeniem pierwszego, ale nie nadpisuje go.
5. Zapisz tempo, root note, długość, wersję efektów i pochodzenie źródła.

**Ocena:** nowe audio wnosi konkretną cechę; nie ma przypadkowo uciętych
ogonów ani zmian poziomu mylonych z poprawą. Render do resamplingu wymaga
działającej ścieżki eksportu; nie deklaruj go na podstawie samego planu.

## T08 — Filtr i obecność warstw jako aranżacja

**Kiedy:** hipnotyczny groove ma się rozwijać bez wymiany instrumentarium.
Trop: research Daft Punk, Picotto, Hawtina; autorski eksperyment.

Ułóż 32 takty z jednej palety. 1–8: ograniczona góra motywu; 9–16: stopniowe
otwarcie filtra; 17–24: pełna barwa i dodatkowy akcent; 25–32: wycofanie jednej
roli i krótkie echo na końcu. Zmieniaj jeden główny parametr na frazę.

**Ocena:** słychać zmianę kierunku, mimo tej samej melodii. Rezonans i saturacja
nie powodują niezamierzonego skoku poziomu. Nie kopiuj stałej częstotliwości
cutoff między wtyczkami — ich zakresy/skale są różne.

## T09 — Mikroedycja i przejście bez nowego risera

**Kiedy:** ostatni takt frazy ma zapowiedzieć zmianę.
Trop: BT i sampling w researchu; nasz przepis, nie transkrypcja.

Na ostatnim takcie użyj istniejącego uderzenia: dwa powtórzenia ósemkowe,
dwa szesnastkowe, potem pauza lub wybrzmienie. Zachowaj czytelną granicę frazy.
W innym wariancie usuń tylko końcową ósemkę kicka; nie zmieniaj całej perkusji.
Dla audio zastosuj odpowiednie krótkie fades, pozostawiając naturalny transjent.

**Ocena:** powrót groove'u następuje w zamierzonym miejscu; brak klików i
nakładających się ogonów. Skrócenie klipu nie gwarantuje ciszy w efektach send.
W Pattern Clip offsety są tickami, w Audio Clip mają inną semantykę — nie mieszaj.

## T10 — Zapowiedź tematu i kulminacja przez kontrast

**Kiedy:** wszystkie elementy pojawiają się od początku lub drop niczego nie zmienia.
Trop: publiczna lekcja Armina „Arranging”; Guetta w researchu.

1. Pokaż rytm/nuty basowe progresji bez pełnego leada.
2. W kolejnej sekcji ujawnij fragment plucka. Pełny temat zostaw na później.
3. Przed kulminacją odejmij jedną rolę lub ogranicz pasmo/ogon efektów.
4. W wariancie B zmień moment rozwiązania harmonicznego zamiast podbijać Master.

**Ocena:** kulminacja przywraca muzyczną informację lub kontrast, nie tylko
większy poziom. Nie stosuj na stałe −2/−4 dB, 95 Hz ani tego samego akordu:
to przykłady z konkretnych sesji, nie reguły wszystkich gatunków.

## T11 — Nagrany jam i montaż zamiast programowania każdej zmiany

**Kiedy:** groove działa, ale aranżacja jest mechaniczna.
Trop: bezpośredni wywiad Coxa z 2022 r.; research Hawtina.

1. Przygotuj 4–6 ról z działającym balansem i kilka wariantów perkusji.
2. Ustal ograniczony czas próby, np. 3 minuty; nagrywaj osobne źródła lub
   automatykę, aby zachować możliwość edycji. MIDI zegara i audio nie myl z nutami.
3. Wykonuj mute, filtr i zmianę akcentów. Nie poprawiaj każdej drobnej nierówności.
4. Oznacz 2–3 najlepsze fragmenty i zmontuj szkic, dopiero potem dopracuj formę DJ.

**Ocena:** routing nagrania nie tworzy sprzężenia; ślady mają wspólny start;
wartościowe nieoczekiwane zmiany zostają. Nie zakładaj automatycznej rejestracji
przez MCP, jeśli nie ma potwierdzonego narzędzia i rzeczywistego pliku wynikowego.

## T12 — Samplowany głos jako odpowiedź rytmiczna

**Kiedy:** krótki vocal hook, jungle, French house lub oryginalne przejście.
Trop: rytmiczne podejście Hype’a do scratchu; research Daft Punk.

Nagraj własne dwa–cztery słowa. Wytnij sylaby, zachowując spółgłoski i oddech,
jeżeli służą frazie. Ułóż odpowiedź w przerwie basu/werbla. Wariant drugi może
mieć vocoder: osobne źródło głosu (modulator) i syntezator z nutami (carrier).
Scratch, talkbox, vocoder i korekcja wysokości to różne procesy.

**Ocena:** tekst/rytm działa w kontekście; brak niezamierzonego rozjazdu tempa,
tonacji i formantów. Dla całego wokalu potrzeba kotwic początku, środka i końca
frazy, nie tylko ustawienia początku klipu na siatce.

## T13 — Dobór barwy i funkcjonalny zamiennik wtyczki

**Kiedy:** preset odziedziczony ze starego projektu nie pasuje do nowej roli.
Trop: czat o wtyczkach; wcześniejszy rzeczywisty błąd Astronomic/Growler.

1. Opisz rolę, zakres, mono/poly, atak/release, jasność, modulacje i kontekst.
2. Odczytaj lokalny instrument/preset. Atlas produktów nie dowodzi instalacji.
3. Wybierz dwóch kandydatów, użyj tej samej frazy i wyrównaj poziomy odsłuchu.
4. Zachowaj świadome wybory użytkownika w ich zakresie. Nie zmieniaj presetów
   tylko dlatego, że rekomendacja z historii ma lepszy wynik rankingu.

**Przykłady funkcji:** wavetable/modulacje → lokalny Vital/Surge albo inny
sprawdzony instrument; prosty sub → 3xOsc; ducking → Limiter COMP lub jawna
automatyka głośności; reverb/delay → lokalne natywne efekty. Natywne narzędzie
FL nie jest „darmowym VST”, a jego dostępność zależy od licencji/edycji.
TDR Nova nie jest pełnym Trackspacerem, Supermassive nie jest wierną zamianą
VintageVerb, 3xOsc nie odtwarza automatycznie zachowania sekwencera TB-303.

**Ocena:** barwa pasuje w miksie, zakres funkcji wystarcza, preset daje się
ponownie wczytać. Nowy zakup dopiero po wskazaniu brakującej funkcji.

## T14 — Referencja, balans, mastering i uczciwa ocena

**Kiedy:** gotowy szkic wymaga oceny lub przygotowania do masteringu.

Wybierz konkretną wersję referencji i rolę porównania: dół, gęstość, struktura,
przestrzeń. Odsłuchuj poza własnym łańcuchem masteringu i na wyrównanej
głośności. Sprawdź mono, transjenty, bas, ogony i czytelność motywu/wokalu.
Analiza widma/LUFS/peak opisuje sygnał, nie jakość kompozycji ani tożsamość VST.
Zapisz metodę pomiaru true peak; estymacji nie opisuj jako certyfikowanego wyniku.

**Ocena:** plik, miks i muzyka mają oddzielne statusy. Stałe −14 LUFS ani
−6 dBFS premiksu nie są uniwersalnym celem. Jeśli eksport/mastering jeszcze
nie działa w danym środowisku, nie oznaczaj zadania jako gotowe do wydania.
