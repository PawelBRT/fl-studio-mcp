# Instalacja skryptu mostka w FL (fork od 15.11.2026)

Skrypt `fl_studio/bridge/fl_script/device_UniversalBridge.py` działa wewnątrz FL, nie w tym repozytorium. FL uruchamia
kopię z własnego katalogu użytkownika, więc zmiana w repozytorium nie ma żadnego skutku, dopóki ta kopia nie zostanie
podmieniona i skrypt nie zostanie wczytany od nowa. Nic w repozytorium nie robi tego samo (testy używają katalogu
tymczasowego, serwer MCP niczego nie instaluje).

## Gdzie leży zainstalowana kopia

`<katalog danych FL>/Settings/Hardware/Universal Bridge/device_UniversalBridge.py` (domyślnie `<Documents>/Image-Line/FL Studio/...`, przy przeniesionych danych wg rejestru, zob. niżej)

`<Documents>` to folder Dokumenty użytkownika (Windows: Known Folder). Gdy dane FL przeniesiono, domyślny katalog
wynika z rejestru Windows (od 15.11.2026): wartość `Shared data` w `HKCU\Software\Image-Line\Shared\Paths` plus
`FL Studio`, o ile ten folder istnieje; inaczej wraca domyślny `<Documents>/Image-Line/FL Studio`. Kolejność:
`--user-data-dir`, zmienna `FL_STUDIO_USER_DATA_DIR`, rejestr, Dokumenty. Kod: `fl_studio/bridge/install.py`
(`user_data_dir`, `registry_user_data_dir`, `target_path`, `deploy`; test z atrapą rejestru:
`tests/test_bridge_install_registry.py`). Instalator nadal tylko kopiuje plik; odczyt rejestru jest tylko do odczytu.

## Instalator istnieje

```
.venv/Scripts/python.exe -m fl_studio.bridge.install            # kopiuje i stempluje
.venv/Scripts/python.exe -m fl_studio.bridge.install --print-source   # tylko ścieżka źródła
```

`deploy()`:

1. wymaga istniejącego folderu `Settings/Hardware` (FL tworzy go przy pierwszym uruchomieniu), inaczej błąd;
2. wstawia do kopii skrót SHA-256 oryginalnego pliku w miejsce pustego `BRIDGE_SOURCE_SHA256 = ""  # injected-by-install`
   (skrypt sam nie potrafi go policzyć: FL nie pozwala czytać plików);
3. jeśli w miejscu docelowym leży inna kopia, najpierw zapisuje ją jako `device_UniversalBridge.py.bak-<data-czas>`;
4. zapisuje nową kopię. Gdy zainstalowana kopia jest już bajt w bajt taka sama, nic nie robi (`changed: false`).

Zainstalowany skrót to SHA-256 bajtów pliku z repozytorium. Plik w repozytorium ma końce linii LF (`.gitattributes`:
`-text`), więc skrót jest wersją LF; kopia zbudowana z checkoutu CRLF zgłosi skrót CRLF, który host też akceptuje
(`write_rules.accepted_source_hashes()`: dokładnie te dwie wersje nowego skryptu, i żadna inna).

## Po instalacji FL trzeba zrestartować

FL wczytuje skrypty kontrolera przy starcie i przy zmianie przypisania portu MIDI. Po podmianie pliku: zrestartować FL
(albo, jeśli skrypt ma być tylko przeładowany, `View > Script output > Reload script` w otwartym FL). Restart zamyka
bieżący projekt, więc robi go wyłącznie właściciel albo nadzorca z jego zgodą, po zapisie projektu; serwer MCP tego nie
robi i nie wolno zamykać sesji właściciela, żeby "naprawić" stan (reguła 1 z `AGENTS.md`).

Port MIDI i przypisanie `Universal Bridge` zostają bez zmian (`README.md`, krok 3). Widok Script output kończy się
`ready: MIDI`.

## Co host robi, dopóki FL uruchamia starą kopię

| Sytuacja | Zachowanie |
|---|---|
| Dotychczasowe odczyty `fl_state` (21 zakresów) | działają jak dotąd; odczyty nie są ograniczone hashem |
| `fl_state` zakresy `api_inventory`, `markers`, `shuffle_rec` | `ok: false`, kod `BRIDGE_SCRIPT_OUTDATED`, `outcome: refused`; komunikat mówi, że FL ma starszą kopię i odsyła do tego pliku; do FL nic nie zmieniono |
| Każdy zapis (`fl_set`, `fl_patterns`, `fl_transport`, `fl_save_version`, `fl_write_mode`) | odrzucony przed wysłaniem: `BRIDGE_SOURCE_MISMATCH` ("the running bridge script is not the one the write contracts were extracted from ... install the current script and restart FL"), nic nie wysłano, zatrzask nie zakładany |
| Odczyt po zapisie w trakcie operacji | `POSTREAD_BRIDGE_SOURCE_MISMATCH` (nie zdarza się przy poprawnym przebiegu: zapis i tak nie ruszył) |

Czyli po wdrożeniu kodu hosta, a przed instalacją skryptu, FL można tylko czytać. Zapisy wracają po instalacji.

## Weryfikacja po restarcie

1. `fl_state connection`: `session.bridge_source_sha256` równe skrótowi LF nowego skryptu (zob. `docs/CHANGELOG.md`
   z 15.11.2026 albo `fl_studio/data/bridge_write_contracts.json`, `source_sha256`) albo jego wersji CRLF.
2. `fl_state api_inventory {"module": "midi"}` i `fl_state markers` zwracają `ok: true`; `fl_state shuffle_rec` zwraca
   `raw_value` (jednostka porównana z "Main Swing" w UI dopiero w próbie na żywo).
3. Dopiero potem zapisy (`fl_write_mode`) znów przechodzą kontrolę skrótu.
