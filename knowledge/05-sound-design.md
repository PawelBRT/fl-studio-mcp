# Sound design z syntezy

Ten rozdział dotyczy syntezy, gdy pasuje ona do briefu. Nie ustanawia globalnego zakazu sampli. Wartości są propozycjami do odsłuchu; dostępne parametry zależą od instrumentu. Sprawdź instalację, polifonię i preset. Nie zakładaj, że FLEX albo każdy inny instrument pozwoli edytować wszystkie etapy syntezy. Nieprofilowanych parametrów nie zmieniaj „na ślepo”. Zobacz `12-brzmienia-presety-template.md`.

## Bas: sub + saturowana piła
- Warstwa sub: sinus lub trójkąt, oktawa niżej, mono, bez efektów stereo.
- Warstwa środka: piła (1–2 oscylatory, lekki detune 5–10 centów), low-pass 300–800 Hz z envelope (szybki attack, decay 100–250 ms), saturacja albo distortion po filtrze.
- High-pass warstwy środka w okolicy 100–150 Hz, żeby nie dublowała subu.
- Glide lub portamento 20–60 ms w liniach legato.

## Supersaw / lead trance
- 7–9 głosów piły, detune umiarkowany, stereo spread szeroki.
- Low-pass otwarty z lekką rezonansem, envelope z attackiem 5–20 ms.
- Chorus lub unison, potem pogłos (send, długi) i delay 1/8 lub 3/16 (send).
- High-pass na leadzie w okolicy 150–250 Hz, żeby zrobić miejsce basowi.

## Pluck
- Piła lub kwadrat, envelope filtra z decayem 150–400 ms, sustain 0.
- Delay synchronizowany (1/8 kropkowana) i krótki pogłos.

## Pad
- 2 oscylatory (piła i kwadrat lub wavetable), wolny attack (300–1500 ms), długi release.
- Low-pass z wolnym LFO (0,1–0,5 Hz) albo automatyzacja filtra między sekcjami.
- High-pass w okolicy 200–300 Hz w miksie z basem.

## Arpeggio modularne (TEKFOLK)
- Krótki dźwięk (pluck, piła z filtrem), wzorzec 1/16 lub 1/8 trioli, ruch filtra przez LFO zsynchronizowane z taktem (2–8 taktów na cykl).
- Zmieniaj długość nuty i otwarcie filtra między sekcjami zamiast dokładać nowe instrumenty.

## Ostinato „skrzypiec” bez sampla
- Piła z formantem lub filtr band-pass (1–3 kHz), vibrato 5–6 Hz z opóźnieniem, krótkie glide'y między dźwiękami.
- Alternatywa: sampel skrzypiec z Loopcloud, jeżeli pasuje do aktualnego briefu.

## Perkusja
- Stopa: wybierz w Loopcloud (`find_samples` z tagami kick, tonacja z `02-harmonia.md`) albo zsyntetyzuj (sinus z envelope wysokości, 150 Hz → 45–55 Hz w 30–80 ms, plus klik).
- Stopę dostrój do tonacji (`06-miks.md`). Clap i snare warstwuj z krótkim pogłosem.
- Hi-haty: szum z high-passem albo sample. Różnicuj velocity i dodaj swing.

## Saturacja taśmowa / analogowy charakter
- Lekka saturacja na grupach (perkusja, bas, synthy), a nie mocna na sumie.
- Wow/flutter tylko na pojedynczych elementach i słyszalnie celowo.
