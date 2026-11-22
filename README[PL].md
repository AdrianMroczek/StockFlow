# StockFlow

StockFlow to lokalna aplikacja webowa do rejestrowania transakcji i śledzenia wartości portfela inwestycyjnego. Wykorzystuje NiceGUI, DuckDB oraz dane rynkowe z Yahoo Finance.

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

Aplikacja jest dostępna pod adresem `http://localhost:8001`. Przy pierwszym uruchomieniu katalog `data` i baza `data\stockflow.duckdb` są tworzone automatycznie.

## Uruchomienie w Dockerze

```powershell
docker compose up --build
```

Dane są przechowywane w bind mount `./data:/app/data`, więc przetrwają ponowne utworzenie kontenera. Kontekst budowania Docker wyklucza lokalną bazę, pliki `.env`, repozytorium Git, cache i środowiska wirtualne.

## Dane i eksport

Zakładka **Dane i Ustawienia** umożliwia:

- ręczne dodawanie, edycję i usuwanie transakcji,
- filtrowanie historii transakcji,
- import CSV,
- pobranie wszystkich transakcji jako CSV lub JSON.

Eksport używa schematu w wersji `1` i nie zawiera wewnętrznych identyfikatorów bazy, historii audytu ani cache cen. JSON zawiera pole `schema_version`, znacznik `exported_at` i listę `transactions`; CSV zawiera `schema_version` jako kolumnę. Wyeksportowany CSV może zostać ponownie wczytany przez istniejący importer.

Pliki bazy, cache i importowane/eksportowane dane powinny być traktowane jak dane prywatne.

## Konfiguracja

Domyślna waluta, okna średnich kroczących, limity czasu i ustawienia Yahoo Finance znajdują się w `app\constants.py`. W obecnej wersji nie ma konfiguracji przez zmienne środowiskowe. Ścieżka bazy jest ustawiona w `app\database.py`, a ścieżka cache notowań w `app\portfolio.py`.

## Kontrola jakości

```powershell
python -m pip install -r requirements-dev.txt
ruff check --select E4,E7,E9,F app tests
python -m unittest discover -s tests -v
```

Workflow `.github\workflows\ci.yml` wykonuje lint i testy dla każdego pull requesta na Ubuntu z Pythonem 3.13.

## Znane ograniczenia

- interfejs nasłuchuje na `0.0.0.0:8001` i nie ma wbudowanego uwierzytelnienia; nie wystawiaj aplikacji bez dodatkowej ochrony, np. localhost, proxy z uwierzytelnieniem i TLS,
- aplikacja obsługuje jeden ledger/konto,
- nie ma automatycznego backupu ani procedury restore,
- notowania są dostarczane przez zewnętrzny serwis Yahoo Finance i mogą być niekompletne lub chwilowo niedostępne,
- walutowanie wielowalutowe nie dokonuje przeliczania kursów walut na PLN.
