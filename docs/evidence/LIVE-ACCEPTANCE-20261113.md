# Próba nowego serwera na żywym FL — wynik, 13.11.2026 (Claude Code)

> Kopia raportu z `audit/restructure/`. Surowe pliki JSON (`live-*.json`) są w lokalnym archiwum: `archive/audit/restructure/`. Kopie testowe FLP: `projects/_live-tests/` (lokalnie). Skrypty prób: `scripts/live_*.py`.


Zgoda właściciela z 13.11 wieczorem na pracę na otwartym FL. Projekt testowy:
`projects/_live-tests/20261113/live-test-scratch.flp`† (kopia
`archive/audit/stage1o/Stage1o-mixer-baseline.flp`†). Nie zapisano go po próbie. FL
26.1.7 build 5654, transport MIDI przez loopMIDI. Stary broker działał, ale
nie miał uruchomionego PostFadera, więc port był wolny. Po próbie FL i
loopMIDI zamknięte, tak jak przed nią.

## Odczyt (`live-read-20261113.json`)

13 z 21 zakresów odpowiedziało poprawnie: connection, project, history,
selection, mixer, mixer_track, peaks, channels, patterns, empty_pattern,
playlist, sequencer, piano_roll_target, api_candidates.

Sześć zakresów wtyczek (plugin_params, plugin_scan, preset_count, presets,
current_preset, pad_map) nie zostało sprawdzonych: skrypt próby nie podał im
celu, więc mostek odmówił. To brak w skrypcie próby, nie wynik o tych
zakresach. `shuffle` odmawia zgodnie ze znanym F48.

## Zapis (`live-write-20261113.json`)

| Krok | Wynik |
|---|---|
| Zapis przy wyłączonym trybie zapisu | odmowa `WRITE_MODE_OFF`, nic nie wysłano |
| Włączenie trybu zapisu | zastosowano, potwierdzone drugim odczytem |
| Błędny stan „przed” | odmowa `PRECONDITION_FAILED`, wartość bez zmian, bez zatrzasku |
| Mikser: głośność dB 0 → −3 → 0 | zastosowano i zweryfikowano niezależnym odczytem, dwa razy |
| Tempo 130 → 131 → 130 | zastosowano i zweryfikowano, dwa razy |
| Kanał: głośność → 0,5 → powrót | zastosowano i zweryfikowano, dwa razy |
| Wyłączenie trybu zapisu | zastosowano, potwierdzone |

Zatrzask na końcu: brak.

## Co próba zmieniła w kodzie

1. **Hash skryptu mostka.** FL zgłasza hash wersji CRLF tego samego pliku
   (`f9704dd7…`), katalog miał hash wersji LF (`22fcaeed…`). Pierwotnie
   blokowałoby to wszystkie zapisy. `write_rules.accepted_source_hashes`
   przyjmuje teraz oba warianty końców linii tego samego kodu i nic więcej.
2. **Reguła 4a.** Mostek zgłasza własną odmowę przy błędnym stanie „przed”
   jako wynik nieznany, co zakładało zatrzask po zwykłej nieaktualnej
   wartości (pierwszy przebieg, `...-run1-latched.json`). Teraz taka odmowa
   liczy się jako odmowa tylko przy trzech zgodnych dowodach: tekst mostka,
   zero ukończonych taktów procedury i niezmieniony niezależny odczyt.

## Błędy własne w trakcie

- Drugi przebieg zaczął się z włączonym trybem zapisu po przerwanym
  pierwszym, więc krok „odmowa przy wyłączonym trybie” faktycznie ustawił
  −3 dB na ścieżce 1 kopii testowej. Przywrócone ręcznie, skrypt wyłącza
  teraz tryb zapisu na starcie (`...-run2-script-error.json`).
- Trzeci przebieg użył złego pola odcisku kanału (`target_fingerprint`
  zamiast `channel_fingerprint`). Mostek poprawnie odmówił
  (`...-run3-wrong-fingerprint-field.json`).

## Otwarte obserwacje

- **Pierwsze połączenie świeżego procesu bywa nieudane** (`NOT_CONNECTED`),
  a kolejna próba po 3 s przechodzi. Wystąpiło kilka razy. Przyczyny nie
  ustaliłem; pasuje do znanego F31 (spóźnione hello). Serwer długo żyjący
  łączy się raz, ale warto dodać jedno ponowienie odczytu połączenia.
- Raz połączenie zniknęło w trakcie serii i wróciło dopiero po restarcie FL
  i loopMIDI. Nie sprawdzałem panelu loopMIDI, więc nie wiem, czy to było
  wyciszenie portu (F42).
- Nieudany odczyt migawki przed zapisem powoduje odmowę zapisu
  (`NOT_HANDSHAKEN`) zamiast zapisu bez migawki. Bezpieczne, ale niezgodne z
  zamiarem; do poprawy.

## Nie sprawdzono na żywo

Parametry i presety wtyczek, patterny i playlista (kopia testowa nie ma
patternów), EQ, wysyłki, routing, zapis nowej wersji, Gopher, pozostałe
operacje transportu. Poziom dowodu w rejestrze pozostaje `synthetic_test`
poza trzema sprawdzonymi operacjami zapisu i trybem zapisu.

† Not included in the public release / poza wydaniem publicznym.
