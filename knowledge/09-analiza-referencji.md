# Analiza utworów referencyjnych

Cel: zrozumieć, jak zbudowany jest dobry utwór, i przenieść te wnioski na własny, a nie kopiować go.

## Procedura (narzędzia MCP)
1. **Plik**: najwyższa jakość, kupiony WAV lub FLAC, a nie zapis ze streamingu. Pliki stratne brzmią o około 0,8–1 dB głośniej (Sonarworks).
2. **Pomiar całości**: `postfader/audio_analyze_file` daje LUFS, TP, LRA, pasma, stereo i dynamikę.
3. **Tempo i tonacja**: `postfader/audio_estimate_tempo_and_key`, potem potwierdzenie słuchem i zapis kodu Camelot.
4. **Struktura**: `local/analyze_structure` z podanym BPM i offsetem pierwszego taktu. Wynik to energia na takt, pasma (sub, bas, środek, góra) na takt, granice sekcji (zmiany energii na granicach 8 taktów) i proponowane etykiety.
5. **Melodia i hook**: `postfader/audio_transcribe_melody` daje szkic, który poprawiasz słuchem.
6. **Mapa referencji**: wypełnij szablon niżej i zapisz go w `knowledge/referencje/<artysta - tytuł>.md`.

## Czego słuchać (Sonarworks, praktyka)
- **Dół**: kto niesie sub (stopa czy bas), jak siedzą razem, ile jest poniżej 40 Hz.
- **Element prowadzący**: na wierzchu czy w środku miksu, jak jasny.
- **Balans tonalny**: pasma względem siebie (porównaj `spectrum.bands`).
- **Szerokość**: co jest szerokie, co mono.
- **Dynamika**: o ile drop jest głośniejszy od breakdownu (short-term LUFS i energia na takt), jak bardzo ściśnięte jest całe nagranie (crest factor, LRA).
- **Aranżacja**: co wchodzi i wychodzi na granicach, jak zbudowane są przejścia (odejmowanie? filtr? harmonia?).

**Zawsze porównuj przy wyrównanej głośności.** Master komercyjny bywa około 9 dB głośniejszy od roboczego miksu (Sonarworks).

## Szablon mapy referencji
```
# <Artysta – Tytuł>  (plik, sha256)
BPM: ...   Tonacja: ... (Camelot ...)   Długość: ... taktów
LUFS int: ...  TP: ...  LRA: ...  crest: ...  korelacja: ...
Pasma (energy_share): sub ... low ... low_mid ... mid ... high_mid ... presence ... air ...

| Takty | Sekcja | Energia 1–10 | Co gra / co się zmienia | Przejście |
|---|---|---|---|---|
| 1–16 | Intro | 3 | stopa, hh | — |
...

Hook: (opis, rytm, zakres, ile taktów)
Progresja: (stopnie)
Wnioski do przeniesienia (max 5):
1. ...
Czego NIE kopiować: ...
```

## Pułapki
- Za dużo referencji i gubienie własnej wizji. Referencja ma być sprawdzianem, nie kulą.
- Ocenianie „na oko” bez pomiaru. Zmęczenie słuchu: rób przerwy i krótkie A/B.
- `analyze_structure` wskazuje zmiany energii, a nie intencję. Etykiety sekcji to hipotezy do potwierdzenia słuchem.
