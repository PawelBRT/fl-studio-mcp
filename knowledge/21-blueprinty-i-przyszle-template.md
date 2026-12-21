# Blueprinty — od instrukcji do przyszłych template’ów FL Studio

19.10.2026. Status: **specyfikacje koncepcyjne i ćwiczenia, nie gotowe FLP/FST**.
Synteza analiz z rozdziału 19. Nie są to oryginalne projekty ani dokładne mapy
utworów artystów. Celem jest odtwarzalna organizacja i możliwość zmiany muzyki,
nie identyczny hook w każdym nowym utworze. Przykłady zakładają 4/4 i stałe tempo.

Dane sześciu map sekcji zapisano także w [blueprinty-1.0.json](przyklady/blueprinty-1.0.json)
do dalszego wykorzystania. To format dokumentacyjny, **nie** wejście
`arrangement_build` ani uruchamialna receptura brokera. Potrzebne jest jeszcze
powiązanie rzeczywistych zasobów, patternów, celów i dostępnych operacji.

## Trzy oddzielne warstwy

1. **Studio Base:** role kanałów, sprawdzony routing, referencja, zapis i pomiar.
   Bez obowiązkowej tonacji, melodii, wybranego brzmienia i limitera.
2. **Blueprint aranżacji:** długości i funkcje sekcji, paleta ról, wariacje,
   sposoby przejść. Można zastosować do już istniejących materiałów.
3. **Przykład edukacyjny:** konkretne własne nuty/audio i ustawienia do porównań.
   Nie ładuje się domyślnie do każdego projektu.

## Wspólna baza techniczna

Role: KICK, DRUMS, PERC, SUB, MID_BASS, CHORDS, LEAD, RESPONSE, PAD, VOCAL,
ATMOS, FX. Nie każda jest potrzebna w każdym projekcie. Numery kanałów/insertów
przypisujemy dopiero po sprawdzeniu sesji; numer Playlist nie jest numerem miksera.

Przykładowy graf: źródła → DRUM/BASS/MUSIC/VOCAL BUS → PREMASTER → MASTER.
FX returns również mają jedną jawną drogę do sumy. Źródło skierowane do BUS
nie powinno nieświadomie grać drugi raz prosto na Master. Ghost sidechain
steruje detektorem, ale nie trafia słyszalnie do wyjścia. Referencja ma omijać
przetwarzanie własnego utworu i nie może przypadkiem wejść do eksportu.
Jeśli procesory są na Master, wyjście referencji na Master ich nie ominie:
trzeba zastosować sprawdzony inny tor monitorowania albo przenieść własne
przetwarzanie na PREMASTER, z pozostawieniem bezpiecznego toru odsłuchu.

## B01 — Melodyczny extended trance

Inspiracje metody: Ottaviani + Armin, T01/T02/T03/T06/T10. Autorski skrót
do 176 taktów zamiast automatycznego użycia każdego 192-taktowego przykładu.
136 BPM → **310,59 s, ok. 5:11**, bez ogona renderu.

| Takty | Funkcja | Rozwój |
|---|---|---|
| 1–16 | DJ intro | rytm, mało dominującej harmonii |
| 17–48 | Groove | bas, zapowiedź nut/progresji, krótki pluck |
| 49–64 | Temat A | rozpoznawalna fraza, bez wszystkich warstw naraz |
| 65–96 | Breakdown | harmonia, pełniejszy temat, kontrast rejestru i gęstości |
| 97–112 | Napięcie | odpowiedź/puls, kontrolowany ogon przestrzeni |
| 113–144 | Kulminacja | pełny groove, temat i późniejszy wariant odpowiedzi |
| 145–176 | DJ outro | odejmowanie melodii, zostaje czytelny rytm |

Test: temat działa bez FX; lead i odpowiedź mają osobne funkcje; intro/outro
dają miejsce drugiemu nagraniu. Nie wymusza strojów ani presetów artystów.

## B02 — Groove techno / tech-trance

Inspiracje metody: Cox — jam, Picotto — charakter basu i kontrast,
T03/T05/T08/T09/T11. 134 BPM, **192 takty, 343,88 s ≈ 5:44**.

| Takty | Funkcja | Rozwój |
|---|---|---|
| 1–16 | Intro | kick i wybrane akcenty |
| 17–32 | Bas | jeden charakterystyczny rytm |
| 33–64 | Groove A | riff, filtrowanie, mikrozmiany |
| 65–96 | Ewolucja | wariant perkusji albo obwiedni, nie kolejny przypadkowy lead |
| 97–112 | Redukcja | celowe ograniczenie jednej roli, zachowany ruch |
| 113–144 | Groove B | najlepszy fragment wariantu/jamu |
| 145–176 | Mutacja | nowy akcent lub odpowiedź istniejącego motywu |
| 177–192 | Outro | rytmiczna przestrzeń do miksowania |

Test: fragment bez leada sam podtrzymuje groove. Wariant tech-trance może mieć
dłuższy break i womp, ale nie jest to wymagane dla groove techno.

## B03 — French house / sample laboratory

Inspiracje metody: różne epoki Daft Punk; nie mieszamy ich automatycznie.
T07/T08/T09/T12. 128 BPM, **176 taktów, 330 s = 5:30**.

| Takty | Funkcja |
|---|---|
| 1–16 | Intro perkusyjne |
| 17–32 | Bas i groove |
| 33–64 | Główny samplowany motyw, ewolucja filtra |
| 65–80 | Break, zmiana kombinacji źródeł |
| 81–112 | Powrót z inną odpowiedzią lub artykulacją |
| 113–128 | Wariant rytmu/cięć |
| 129–144 | Finał groove’u |
| 145–176 | DJ outro |

Test: sample pochodzą z nazwanych źródeł, cięcia są odtwarzalne, filtr i
kompresja nie zabierają rytmu. Wariant organiczny zachowuje dynamikę wykonania;
nie wymaga mocnego pompowania tylko dlatego, że inspiracją jest Daft Punk.

## B04 — Jungle / breakbeat remix

Inspiracja metody: Hype, T04/T09/T12. 174 BPM, **224 takty, 308,97 s ≈ 5:09**.

| Takty | Funkcja |
|---|---|
| 1–32 | Break/perkusja w intro |
| 33–48 | Teaser basu i sampla |
| 49–96 | Główna sekcja A, break A/B |
| 97–112 | Wariacja, odpowiedzi werbla/scratchu |
| 113–128 | Kontrast |
| 129–176 | Sekcja B, inne frazowanie basu |
| 177–192 | Wariacja cięć |
| 193–224 | Outro perkusyjne |

Test: tempo breaków i half/double-time sprawdzone; ghost notes i ataki
zachowane; krótkie wokale odpowiadają rytmowi zamiast zakrywać główny werbel.

## B05 — Dark club / future-rave study

Inspiracja metody: research Guetty, T01/T03/T06/T10. **128 BPM, 160 taktów,
300 s = 5:00**. To autorska mapa, nie „Titanium” przepisane na Playlist.

| Takty | Funkcja |
|---|---|
| 1–16 | DJ intro |
| 17–32 | Groove i krótki motyw |
| 33–48 | Breakdown |
| 49–64 | Napięcie rytmem/harmonią |
| 65–80 | Drop A |
| 81–96 | Wariant artykulacji |
| 97–112 | Główny kontrast |
| 113–128 | Drop B z określoną zmianą |
| 129–160 | DJ outro |

Test: kontrolowany dry/wet, duża przestrzeń nie zasłania ataku. Wycięcie kicka
nie musi wyłączać ghost-duckingu; zapisz, jakie zachowanie wybrano.

## B06 — Dłuższy vocal trance, referencja Playa de Ibiza

Wyłącznie propozycja z czatu o konkretnym Extended Mix. **138 BPM, 240 taktów,
417,39 s ≈ 6:57**. Zbieżność długości z nagraniem nie dowodzi identycznej mapy.

| Takty | Funkcja |
|---|---|
| 1–32 | Intro |
| 33–64 | Groove |
| 65–80 | Zapowiedź motywu |
| 81–112 | Breakdown i wokal |
| 113–128 | Powrót pulsu |
| 129–160 | Kulminacja A |
| 161–176 | Kontrast |
| 177–208 | Kulminacja B |
| 209–240 | Outro |

Test: tożsamość wersji referencji i siatka potwierdzone na audio; wokal ma
kotwice początku/środka/końca oraz ocenę relacji z akordami. Nie przypisuj mu
Spire ani Fm jako pewnej cechy oryginału bez odpowiedniego dowodu.

## Reguły przeliczeń i adaptacji

Dla 4/4 i stałego BPM: `sekundy = liczba_taktów × 4 × 60 / BPM`.
Początek taktu N: `(N−1) × 4 × 60 / BPM`. Koniec zakresu 17–32 wypada na
początku taktu 33. W eksporcie dochodzi ewentualny ogon efektów.
Zmiana tempa, pickup lub mapa tempa wymaga innego przeliczenia.
Skala energii 1–10 w dawnych wykresach jest modelem koncepcyjnym, nie LUFS.

Nie próbuj skracać utworu wyłącznie zwiększeniem BPM. Przedłużając formę,
zaplanuj rozwój frazy; duplikacja klipu nie skomponuje nowego materiału.

## Powiązanie z MCP — sprawdź kontrakt przed wykonaniem

| Etap | Istniejący punkt wejścia | Co nadal trzeba potwierdzić |
|---|---|---|
| Znalezienie instrukcji | local/kb_search i kb_read | karta pasuje do briefu |
| Rozpoznanie funkcji | local/capability_search, studio_tools | platforma, schemat i dowód live |
| Materiały/tempo/kotwice | production_preflight, audio_prepare | deklarowane BPM i kotwice nie są pomiarem |
| Harmonia | harmony_review | rozstrzygnięcie napięć odsłuchem |
| Paleta | sound_selection_inventory/plan/apply | rzeczywisty cel, preset i odsłuch |
| Aranżacja offline | local/arrangement_build | nie otwiera sam pliku FLP; osobna walidacja |
| Zapis kolejnej wersji | postfader/fl_save_new_version | aktywna sesja/mostek, warunki zapisu |
| Porównanie FLP | local/project_verify | jawne not_compared; nie ocenia muzyki |
| Odsłuch/eksport | aktualnie potwierdzona droga danego stanowiska | otwieranie/render bez pulpitu nadal wymaga prac; nie oznaczaj gotowe |

Są to punkty nawigacyjne, nie gotowy JSON do wysłania ani nowa receptura
brokera. Patcher/Slicex/Project Bones i specjalistyczne funkcje Loopcloud
mogą wymagać dodatkowego adaptera. Nie utożsamiaj katalogowego wyszukiwania
sampli z wykonaniem Jamahook AI Search w aplikacji.

## Kiedy blueprint stanie się gotowym template’em

Wymagane: wersja FL i wtyczek, manifest zależności/zasobów, źródła presetów,
graf routingu bez zdwojeń, mapy rzeczywistych celów/parametrów i makr,
działające zapisz–otwórz–odtwórz na docelowym stanowisku, krótki render kontrolny,
raport zgodności i odsłuch. Test na nowym folderze/użytkowniku wykazuje brak
zależności od prywatnych absolutnych ścieżek. Dodatkowo brak sampli bez
odpowiedniej licencji, brak brakujących wtyczek i niezamierzonych wersji trial.

Proponowany pakiet: FLP + presety w natywnych formatach + własne testowe MIDI
i audio + manifest + README + wyniki. Nie generuj pozorowanego pliku FST przez
zmianę rozszerzenia JSON. Kolejność: lekki Studio Base, jeden testowany blueprint,
następnie warianty; nie sześć niezweryfikowanych FLP naraz.
