# fl_state: odczyt stanu FL przez mostek MIDI (etap B)

Narzędzie MCP `fl_state(scope, args)` wysyła do mostka w FL **wyłącznie** komendy odczytu
(`READ_COMMANDS` w `fl_studio/providers/midi.py`, podzbiór `READ_ONLY_COMMANDS` skryptu mostka;
test porównuje je przez `ast`). Nie ma ścieżki zapisu. Wymaga uruchomionego FL ze skryptem
Universal Bridge. Jeden proces ma port MIDI: nie uruchamiaj drugiego serwera MCP ani innego klienta mostka obok tego.
Klient (`fl_studio.bridge.client.get_client()`) powstaje przy pierwszym odczycie; samo
utworzenie nie otwiera portu, port i blokada własności otwierają się przy pierwszym wywołaniu.

Argumenty są sprawdzane przed wysłaniem (nieznane klucze odrzucone, typy ścisłe, `bool` nie jest `int`).
Błąd: `INVALID_ARGUMENT` z `path` (np. `args.track`). Dodatkowe reguły (np. zakres kanału względem
żywego projektu) egzekwuje mostek i zwraca je jako `BRIDGE_REJECTED`.

## Zakresy

| scope | komenda mostka | argumenty (opcjonalne, jeśli nie zaznaczono) | wynik |
|---|---|---|---|
| `connection` | `ping` | brak | handshake: wersje, `session_fingerprint`, `bridge_source_sha256`, tryb zapisu, `fl_version` |
| `project` | `project.info` | brak | tytuł, tempo, stan transportu, pozycja, liczby kanałów/patternów/ścieżek, zmiany niezapisane, undo |
| `history` | `project.history` | brak | pozycja i liczba wpisów historii cofania |
| `selection` | `arrangement.selection` | brak | surowe krańce zaznaczenia playlisty (czytane dwa razy), PPQ, podpowiedzi czasu |
| `mixer` | `mixer.list` | `only_used` bool (domyślnie true), `peaks` bool, `max_tracks` int >=1 | `track_count`, `scanned`, ścieżki z gniazdami wtyczek |
| `mixer_track` | `mixer.track` | **`track`** int 0..125 | jedna ścieżka: sloty, EQ, routing, piki |
| `peaks` | `mixer.peaks` | `only_used` bool, `max_tracks` int 1..126 | ramka pików (L/R, głośność, wyciszenie), `partial`, odcisk sesji |
| `channels` | `channels.list` | `global_count` bool (tylko true) | `channel_count` i lista kanałów z globalnymi indeksami |
| `patterns` | `patterns.list` | brak | `current_pattern`, `pattern_count`, lista patternów |
| `empty_pattern` | `patterns.find_empty` | `start` int 1..999 (domyślnie 1) | `empty_pattern` (pierwszy domyślny) i kontrola, że bieżący pattern się nie zmienił |
| `playlist` | `playlist.list` | brak | `track_count` i ścieżki playlisty |
| `sequencer` | `sequencer.get` | **`pattern`** int >=1, **`channel`** int >=0, **`index_scope`**="global" | siatka kroków kanału w bieżącym patternie (mostek nie przełącza patternu) |
| `plugin_params` | `plugin.params` | cel wtyczki + `limit` 1..512 (128), `offset` >=0, `filter` str, `skip_padding` bool | strona parametrów: indeks, nazwa, wartość, tekst; `param_count`, `padding_skipped` |
| `plugin_scan` | `plugin.scan_params` | cel wtyczki + `start`, `end` >=0, `max_indices` 1..8192, `max_results` >=1 | cała realna mapa parametrów w jednym wywołaniu, `truncated`/`truncated_by` |
| `preset_count` | `plugin.preset_count` | cel wtyczki | `preset_count` |
| `presets` | `plugin.presets` | cel wtyczki + `allow_master`, `start` >=0, `limit` 1..256 (64), `include_current`, `include_empty_names` | strona nazw presetów, bieżący preset |
| `current_preset` | `plugin.current_preset` | cel wtyczki + `allow_master` | nazwa/indeks bieżącego presetu i status rozpoznania |
| `pad_map` | `plugin.pad_map` | cel wtyczki + `allow_master` | mapa padów (lub jawna informacja, że API niedostępne) |
| `piano_roll_target` | `creative.piano_roll_target` | brak | zaznaczone kanały, bieżący pattern, widoczność Piano Roll |
| `shuffle` | `channels.main_shuffle` | brak | znormalizowany główny shuffle (dwa równe odczyty) |
| `api_candidates` | `api.candidates` | brak | obecność kilku nazw API FL (nigdy ich nie wywołuje) |
| `api_inventory` | `api.inventory` | **`module`** jeden z: arrangement, channels, device, general, midi, mixer, patterns, playlist, plugins, transport, ui; `offset` >=0, `limit` 1..500 (200) | posortowane publiczne nazwy modułu: `name`, `callable`, dla stałych int `value`; `total`, `next_offset`. Tylko nazwy, nic nie jest wywoływane. Duża strona wraca jako widok `truncated` (zmniejsz `limit`) |
| `markers` | `arrangement.markers` | brak | `count`, `names` (kolejność indeksów FL, do pierwszej pustej nazwy, limit 512), `times_available: false` (brak gettera czasu) |
| `shuffle_rec` | `general.main_shuffle_rec` | brak | `raw_value`, `from_midi_max`, `shuffle_normalized` z `processRECEvent(REC_MainShuffle, 0, REC_GetValue)` (dwa równe odczyty); `semantics_verified: false` (jednostka niesprawdzona z "Main Swing" w UI) |

Trzy ostatnie zakresy istnieją dopiero w skrypcie mostka po forku (15.11.2026), dowód `synthetic_test`. Gdy FL działa ze starą
kopią skryptu, wracają z `ok: false`, `code: BRIDGE_SCRIPT_OUTDATED`, `outcome: refused` (nic nie zmieniono w FL).

**Cel wtyczki** (wspólne klucze `plugin.*`): `target_kind` (`mixer_effect` | `channel_generator` |
`legacy`), `track` int 0..125, `channel` int >=0, `slot` int -1..9, `use_global_index` bool,
`index_scope` `"global"`. Mostek wymaga: dla `mixer_effect` `track` i `slot` 0..9 (bez `channel`);
dla `channel_generator` `channel`, `use_global_index=true`, `index_scope="global"` i `slot` =-1
(jeśli podany, bez `track`). Te zależności między polami nie są powielone w schemacie.

Pewność argumentów: wszystkie nazwy, typy i zakresy pochodzą z kodu handlerów. Niepewne punkty:
`mixer.list` nie sprawdza nieznanych kluczy ani typów (mostek rzutuje `max_tracks` przez `int`);
`project.info` nie czyta argumentów, więc schemat jest pusty; `plugin.current_preset` przekazuje
`**args` do `plugin.presets` (start/limit i tak nadpisuje), stąd tu brak `start`/`limit`.

## Odpowiedź

```json
{"ok": true, "scope": "project", "result": { ...JSON mostka bez zmian... },
 "session": {"session_fingerprint": "<32 hex>", "bridge_source_sha256": "<64 hex>",
             "fl_version": "...", "bridge_protocol": 2, "transport": "midi"},
 "route": {"provider": "midi", "evidence": "synthetic_test"}}
```

`session`: tożsamość związana przez klienta po handshake (`ping`); pola puste (`null`), gdy mostek ich
nie zgłasza (kopia bez stempla instalatora). Pierwszy odczyt połączenia poprzedza `ping`. Po wczytaniu
projektu mostek odrzuca odczyty jako `STALE_TARGET` (nic nie wykonano), aż `fl_state("connection")`
ponownie zwiąże sesję. Odcisk sesji zmienia się wtedy razem z epoką projektu.

## Błędy

`{"ok": false, "code", "message"}`; błędy mostka mają też `outcome`. Nic nie jest ponawiane w tym
module (klient postfader sam powtarza jeden raz odczyt idempotentny po zerwanym łączu).

| code | outcome | znaczenie |
|---|---|---|
| `UNKNOWN_SCOPE` (+`scopes`), `INVALID_ARGUMENT` (+`path`), `NO_ROUTE` (+`unmet`) | brak | odrzucone przed wysłaniem |
| `COMMAND_NOT_ALLOWED`, `BRIDGE_IMPORT_FAILED`, `PORT_OWNED`, `STALE_TARGET`, `PROTOCOL_MISMATCH` | `refused` | nic nie wykonano w FL |
| `NOT_CONNECTED`, `BRIDGE_REJECTED` | `failed` | brak łączności / FL odrzucił komendę |
| `IDENTITY_MISMATCH`, `TIMEOUT`, `TRANSPORT_ERROR`, `UNEXPECTED_ERROR` | `unknown` | odpowiedzi nie da się przypisać lub zerwanie w trakcie; nie powtarzaj na ślepo |
