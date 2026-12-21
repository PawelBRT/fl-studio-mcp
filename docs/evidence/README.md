# Dowody z prób na żywo

Raporty z prób nowego serwera na działającym FL Studio 26.1.7 (build 5654):

- `LIVE-ACCEPTANCE-20261113.md`: pierwsza próba (odczyt 13/21, zapis miksera, tempa, głośności kanału).
- `LIVE-ACCEPTANCE-20261114.md`: próby 2, 3 i 4 (odczyt 20/21, 41/46 operacji zapisu, `fl_open_project`,
  `channel.solo_safe`, dwie operacje zablokowane).

- `GOPHER-COVERAGE-20261114.md`: co Gopher robi i czego odmawia, `approve` na żywo.
- `FILE-TOOLS-EVIDENCE-20261115.md`: narzędzia plikowe i analityczne sprawdzone na prawdziwych danych workspace
  (bez żywego FL), podstawa ich poziomu `native_test`.
- `LIVE-ACCEPTANCE-20261115.md`: pętla `fl_edit_project` na żywo; błąd limitu rozmiaru wykryty przez próbę;
  `raw/` zawiera część JSON-ów tych prób.

Podsumowanie wszystkich dowodów: `docs/COVERAGE.md`.

Surowe logi JSON starszych prób (`live-*.json`, zachowane zatrzaski `*-latch-*.json`) nie są w repozytorium. Leżą w lokalnym,
nieśledzonym archiwum: `archive/audit/restructure/`. Mogą zawierać odciski sesji i lokalne ścieżki. Rejestr operacji
(`fl_studio/data/native_evidence.json`) wskazuje te raporty jako źródło poziomu `native_test`.

Niektóre surowe logi oraz pliki przykładowych projektów z pierwotnych prób nie są publikowane, bo zawierają dane prywatnych projektów autora; raporty, które na nie się powołują, pozostają.
