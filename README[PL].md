# StockFlow

StockFlow to lokalna aplikacja webowa do rejestrowania transakcji i śledzenia portfeli inwestycyjnych. Wykorzystuje NiceGUI (AG Grid i ECharts), DuckDB, pandas oraz dane rynkowe z Yahoo Finance.

Angielska wersja dokumentacji znajduje się w [README.md](README.md).

## Funkcje

- **Wiele nazwanych portfeli**: tworzenie, zmiana nazwy, usuwanie i przełączanie między odizolowanymi portfelami (starsze bazy migrują automatycznie na portfel `IKE`).
- **Zakładka Ogólne**:
  - karty KPI ze zmianą dzień/tydzień oczyszczoną z wpłat i wypłat, niezrealizowanym P/L z pozycji, wagą gotówki oraz największą pozycją,
  - karta zwrotu rocznego / YTD z przełącznikiem lat (`Zwrot YTD RRRR` / `Zwrot RRRR`), liczona uproszczonym wzorem bez Modified Dietz,
  - tabela **Pozycje portfela** w AG Grid metodą średniej ceny (przypięty ticker, sortowanie i filtry, obsługa braku kursu, osobny wiersz `Gotówka`, wiersz sumy, klik otwiera Szczegóły),
  - interaktywny donut składu w **ECharts** (suma w środku, legenda z wartościami i wagami, klik w spółkę otwiera Szczegóły; gotówka nie nawiguje),
  - główny wykres w **ECharts** (`Wartość` / `Zysk` / `Zysk %` / `Drawdown %` oczyszczony z wpłat i wypłat, czerwony w dniach stratnych, zakresy `1M/3M/6M/1R/3R/5R/Max`, zoom i slider).
- **Zakładka Szczegóły**:
  - wykres świecowy **ECharts** z opcjonalnym panelem wolumenu (gdy jest w cache), połączonym crosshairem, zoomem/sliderem, przełącznikiem `SMA`/`EMA` (`12/50/100/200`, włączanie linii z legendy), linią średniej ceny zakupu oraz markerami transakcji `BUY`/`SELL`,
  - dwa osobne kafle **Ranking najlepszych** i **Ranking najgorszych** w AG Grid (5 widocznych pozycji pod scrollem, bez dublowania tickerów).
- **Zakładka Dane i Ustawienia**:
  - formularz zależny od typu operacji (pozycje ułamkowe do 6 miejsc po przecinku, domyślna data dziś i waluta `PLN`, podpowiedzi tickera, walidacja przy polu, ostrzeżenie o możliwej duplikacji),
  - **import CSV z podglądem** (błędy z numerem wiersza blokują zapis, duplikaty wykrywane względem aktywnego portfela),
  - historia transakcji w **AG Grid** (filtry i sortowanie kolumn, kolumna `Wartość`, zaznaczenie wiersza, dwuklik otwiera edycję, usuwanie z toastem **Cofnij** na 10 s opartym na audycie),
  - eksport całej historii do **CSV** lub **JSON** (`stockflow-<portfel>-RRRR-MM-DD.<ext>`).
- **Nawigacja i pamięć widoku**: wyszukiwarka tickera w nagłówku (`/`), skróty klawiszowe (`1/2/3` zakładki, `R` odśwież, `N` nowa transakcja, `/` szukaj — wyłączone w polach formularza i dialogach) oraz trwałość stanu widoku i układu/filtrów AG Grid przez `app.storage.user`.

## Wymagania

- Python 3.13 lub
- Docker i Docker Compose

Uruchomienie aplikacji wymaga dostępu do internetu, aby pobierać notowania. W razie awarii rynku aplikacja może korzystać z wcześniej zapisanych danych cache; brak dostępnych cen jest prezentowany w interfejsie bez przerywania działania aplikacji.

## Uruchomienie lokalne

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python app\main.py
```

Aplikacja jest dostępna pod adresem `http://localhost:8005`. Przy pierwszym uruchomieniu katalog `data` i baza `data\stockflow.duckdb` są tworzone automatycznie.

## Uruchomienie w Dockerze

```powershell
docker compose up -d --build
```

Aplikacja jest dostępna pod adresem `http://localhost:8005` i ma skonfigurowany `HEALTHCHECK`.

- Baza danych i cache notowań są przechowywane w bind mount `./data:/app/data`.
- Preferencje użytkownika NiceGUI (`app.storage.user`) są przechowywane w nazwanym wolumenie `nicegui_storage:/app/.nicegui`.
- Obraz Dockera kopiuje wyłącznie katalog `app` i wyklucza lokalną bazę, pliki `.env`, `.nicegui`, testy, repozytorium Git, cache i środowiska wirtualne.

## Struktura projektu

- `app/main.py` — cienki punkt wejścia (`init_db()`, `ui.run()`).
- `app/ui/` — pakiet UI (`theme.py`, `components.py`, `charts.py`, `grids.py`, `forms.py`, `dashboard.py`).
- `app/charts.py` — czyste funkcje budujące opcje ECharts, obliczenia SMA/EMA i metryki portfela (bez NiceGUI).
- `app/portfolio.py` — koszt pozycji metodą średniej, tabela pozycji, zwroty YTD/roczne, pobieranie i cache OHLC z wolumenem.
- `app/database.py` — schemat DuckDB, zarządzanie portfelami, audyt i przywracanie transakcji, eksport CSV/JSON.
- `app/transaction_rules.py` — typy operacji, normalizacja i walidacja sprzedaży ponad stan.
- `app/constants.py` — domyślne stałe i parametry pobierania danych.
- `tests/` — testy jednostkowe.

## Dane i eksport

Eksport używa schematu w wersji `1` i nie zawiera wewnętrznych identyfikatorów bazy, historii audytu ani cache cen. JSON zawiera pole `schema_version`, znacznik `exported_at` i listę `transactions`; CSV zawiera `schema_version` jako kolumnę, używa kodowania UTF-8, przecinka jako separatora kolumn, kropki dziesiętnej, dat ISO `RRRR-MM-DD` oraz pełnej precyzji liczb dla pozycji ułamkowych. Wyeksportowany CSV przechodzi pełny round-trip przez importer z podglądem.

Pliki bazy, cache, `.nicegui` i importowane/eksportowane dane powinny być traktowane jak dane prywatne.

## Konfiguracja

- `STOCKFLOW_STORAGE_SECRET` — sekret dla `app.storage.user` w NiceGUI (domyślnie wartość lokalna; do nadpisania zmienną środowiskową lub przez `.env` w Docker Compose).
- `NICEGUI_STORAGE_PATH` — katalog przechowywania stanu użytkownika NiceGUI (domyślnie `.nicegui`; w Dockerze `/app/.nicegui`).
- `TZ` — strefa czasowa kontenera w `docker-compose.yml` (ustawiona na `Europe/Warsaw`).

Domyślna waluta, okna średnich kroczących, limity czasu i ustawienia Yahoo Finance znajdują się w `app\constants.py`. Ścieżka bazy jest ustawiona w `app\database.py`, a ścieżka cache notowań w `app\portfolio.py`.

## Kontrola jakości

```powershell
python -m pip install -r requirements-dev.txt
ruff check app tests
ruff format --check app tests
python -m unittest discover -s tests -v
```

Workflow `.github\workflows\ci.yml` wykonuje lint i testy dla każdego pull requesta na Ubuntu z Pythonem 3.13.

## Znane ograniczenia

- interfejs nasłuchuje na `0.0.0.0:8005` i nie ma wbudowanego uwierzytelnienia; nie wystawiaj aplikacji bez dodatkowej ochrony (dla dostępu tylko lokalnego zmień mapowanie w `docker-compose.yml` na `127.0.0.1:8005:8005` albo użyj proxy z uwierzytelnieniem i TLS),
- nie ma automatycznego backupu ani procedury restore,
- notowania są dostarczane przez zewnętrzny serwis Yahoo Finance i mogą być niekompletne lub chwilowo niedostępne,
- transakcje wielowalutowe nie są przeliczane na PLN według kursów walut,
- domyślny `STOCKFLOW_STORAGE_SECRET` jest przeznaczony do lokalnego użytku jednoosobowego i powinien zostać nadpisany zmienną środowiskową poza localhostem.
