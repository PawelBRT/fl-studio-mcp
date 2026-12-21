# Mastering

## Cele głośności i zakres źródeł

Normalizacja odtwarzania nie jest uniwersalnym standardem artystycznego masteringu. Dobierz poziom do materiału, przeznaczenia i odsłuchu A/B; nie stosuj jednej wartości do wszystkich gatunków ani osobnego mastera dla każdej platformy z automatu.

Sprawdzone 2026-10-18: [Spotify for Artists](https://support.spotify.com/nl-en/artists/article/loudness-normalization/) opisuje Normal −14 LUFS, Loud −11 i Quiet −19. Zaleca −14 LUFS integrated i TP poniżej −1 dBTP; dla głośniejszych masterów TP poniżej −2 dBTP. Normalizacja działa podczas odtwarzania i nie obejmuje wszystkich urządzeń/trybów. To konkretna rekomendacja Spotify, nie dowód obowiązkowego poziomu dla całej muzyki.

Dawna tabela innych platform pochodziła z opracowania wtórnego. Nie używaj jej jako aktualnej specyfikacji dostawy bez sprawdzenia dokumentacji odbiorcy. Nie przypisuj też konkretnej platformy publikacji użytkownikowi bez briefu.

Punkt pracy ustal na krótkich porównaniach: zachowane transjenty, czytelność basu/wokalu, brak pompowania i zniekształceń, poprawne wybrzmienia. Zmierz integrated oraz short-term LUFS, TP i dynamikę; uzupełnij odsłuchem. Wersja klubowa i streamingowa mają sens, gdy wymagają tego cel i różnice odsłuchowe, a nie tylko różne nazwy platform.

## True peak i kodeki (Mastering The Mix)
- Mierniki sampli w DAW nie pokazują szczytów między próbkami. Po rekonstrukcji w przetworniku i po kodowaniu do AAC, MP3 lub Opus szczyt rośnie.
- Dobra praktyka to −1 dBTP. Hity z czasów loudness war miały od +1 do +3 dBTP i słychać w nich zniekształcenia.
- W FL ustaw sufit limitera tak, żeby **zmierzony** true peak (`audio_analyze_file` → `loudness.true_peak_dbtp`) był ≤ −1 dBTP. Sam sufit −0,2 dB (jak w niektórych poradnikach) nie wystarcza przy publikacji na streaming.

## Przykładowe procesory w FL — dobieraj tylko potrzebne
1. **Parametric EQ 2**: korekcja potwierdzonego problemu. Nie dodawaj high-passu ani podbicia góry automatycznie; sprawdź wpływ na fazę, transjenty i balans.
2. **Saturacja** (Fruity Blood Overdrive lub Soundgoodizer na małym mixie): bardzo lekko.
3. **Kompresja** (Maximus wielopasmowo albo Fruity Limiter w trybie COMP): 2:1, redukcja 1–2 dB. Na górze szybszy attack i release, na dole i w środku wolniejsze.
4. **Korekcja tonalna** (Parametric EQ 2): szerokie, łagodne ruchy, na przykład shelf powietrza.
5. **Stereo** (Stereo Shaper): tylko jeśli potrzeba, nigdy nie poszerzaj dołu.
6. **Limiter** (Fruity Limiter albo Maximus): gain do docelowego LUFS, sufit ustawiony tak, żeby zmierzony true peak był ≤ −1 dBTP.

Ładowanie i parametry: `plugins_load` na Master (wymaga `allow_master`), mapa parametrów przez `plugins_scan_parameters`, zmiany przez `fl_set_plugin_param` i `fl_set_plugin_param_display`. Zawsze po kolei, z odczytem po każdej zmianie.

## Pętla masteringu (procedura dla modelu)
1. Wyrenderuj premaster i zmierz go (`audio_analyze_file`): LUFS, TP, pasma, korelacja, crest factor.
2. Zmierz referencję tym samym narzędziem (`audio_compare_files`).
3. Ustal cel w jednym zdaniu, na przykład „−12 LUFS, TP −1, mniej 200–400 Hz o około 1 dB, dół jak referencja”.
4. Wprowadź **jedną** zmianę, wyrenderuj i zmierz.
5. Słuchaj przy wyrównanej głośności (ścisz referencję do poziomu mastera), a nie głośniej-lepiej.
6. Porównaj warianty i zatrzymaj iteracje, jeśli nie ma poprawy. Ustal budżet prób i zostaw możliwość cofnięcia zmian; zgodne LUFS nie zastępuje oceny muzycznej.
7. Zapisz końcowe liczby w notatce projektu: LUFS, TP, LRA, crest, korelacja i sha256 pliku.

## Czerwone flagi
- `clipped_samples` > 0, TP > −1 dBTP (dla streamingu), niska korelacja lub mały crest factor wymagające oceny w kontekście (nie uniwersalny dowód błędu), nagłe skoki short-term LUFS między sekcjami niezgodne z aranżacją.
