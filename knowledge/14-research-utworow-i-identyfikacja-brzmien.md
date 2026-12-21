# Research referencji, nut, MIDI i oryginalnych brzmień

Procedura dla modeli i osób uczących się produkcji. Wymaga rzeczywistego researchu;
samo wygenerowanie zapytań nie jest wyszukaniem źródeł.

## Co ustalamy przed analizą

Wykonawca, tytuł, dokładna wersja (radio/extended/remix/remaster), plik lub URL,
znacznik czasu oraz cecha, która interesuje użytkownika. Różne wydania mogą mieć
inne tempo, strukturę, wokal, strojenie i master. Pełny hash identyfikuje lokalny plik.

## Dwie równoległe ścieżki

1. Analiza nagrania: frazy, groove, nuty, harmonia, bas, obwiednia, rejestr,
   jasność, modulacje i efekty. Zapisuj niepewność transkrypcji i separacji.
2. Research źródeł: credits wydania i wydawcy, wywiad producenta/inżyniera,
   oficjalny breakdown, opublikowany projekt/stemy/MIDI, nuty, remake edukacyjny.

Przykładowe zapytania: artysta + tytuł + wersja + "producer interview", "making of",
"project breakdown", "MIDI", "sheet music", "synth preset". Używaj też języka
artysty i nazw producentów. W narzędziu `reference_research_plan` otrzymasz
brief dla wybranych fragmentów; model wykonuje wyszukiwanie w przeglądarce.

## Hierarchia dowodów

- Wypowiedź autora o konkretnym utworze/presie lub oryginalny projekt: silny dowód
  dla tej wersji, ale zanotuj datę i dokładny zakres wypowiedzi.
- Credits potwierdzają autorstwo/wykonawstwo w danym wydaniu, nie cały sprzęt.
- Remake/tutor pokazuje sposób uzyskania podobnego brzmienia, nie dowodzi
  instrumentu oryginalnego nagrania.
- Lista sprzętu studia/artysty nie dowodzi użycia każdego urządzenia w tym utworze.
- Rozpoznanie brzmienia ze słuchu/modelu jest hipotezą do porównania A/B.

Dla twierdzenia zapisuj: treść, źródło i fragment/timestamp, data sprawdzenia,
wersja utworu, confirmed/reported/hypothesis/unknown, a także co je obaliłoby.
Sprzeczne informacje zachowaj z pochodzeniem; nie wybieraj pewnie brzmiącej.

## Czy z MP3 można wskazać dokładną wtyczkę?

Można opisać cechy i zawężać rodzinę brzmień. Ten sam przebieg może powstać
w różnych syntezatorach, być samplem albo warstwą; efekty, miks i stratny kodek
usuwają część wskazówek. Sam MP3 nie niesie jednoznacznego identyfikatora wtyczki.
Dokładna identyfikacja wymaga dodatkowego dowodu. Raport powinien oddzielać:

1. źródło potwierdzone dokumentem;
2. rodzinę syntezy i cechy oszacowane z dźwięku;
3. proponowany lokalnie dostępny instrument i sposób rekonstrukcji;
4. stopień podobieństwa odsłuchu i pozostałe różnice.

Przykładowy brief brzmienia: krótki jasny akord, szybki atak, spadek filtra,
lekko rozstrojone składowe, akcenty poza beatem. To wystarcza do sensownego
szukania patcha; nie uprawnia do stwierdzenia konkretnego modelu sprzętu.

## MIDI i nuty z internetu

Sprawdź źródło i warunki pobrania; nie kupuj bez zlecenia. MIDI backing track,
transkrypcja fana i oryginalny eksport sesji to różne materiały. Przed importem:

- zgodność wersji, metrum, tempa i początku frazy;
- mapowanie ścieżek, kanałów, perkusji, program changes i transpozycji;
- czy plik zawiera akordy/melodię/bas, czy tylko jeden głos;
- błędne/zdublowane nuty, velocity, sustain, pitch-bend i długości;
- odsłuch motywu w oczekiwanym miejscu referencji.

MIDI nie zawiera automatycznie oryginalnego presetu, efektów ani prawdziwego
wokalu. Aktualny importer FLP nie zachowuje każdej możliwej automatyzacji/CC z SMF;
kontroluj obsługiwany zakres i zapisuj pominięte informacje.

## Kreatywne połączenie trzech lub czterech referencji

Wskaż zakres i rolę: A 00:35–00:51 groove, B 01:10–01:26 napięcie, C 02:00–02:16
barwa basu, D 00:45–01:00 funkcja kontrmelodii. Potem zbuduj spójny nowy brief:
jedno tempo docelowe, relacja harmonii/melodii, jeden rdzeń rytmiczny i paleta ról.
Najpierw krótki wariant, potem pełna forma. Nie nakładaj niezmienionych fragmentów
tylko dlatego, że mają podobne BPM/Camelot. Cel „inspiracja” wymaga własnych decyzji
muzycznych; cel „rekonstrukcja” wymaga jawnego zakresu zgodności.
