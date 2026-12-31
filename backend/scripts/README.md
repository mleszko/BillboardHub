# Export i backup (CLI)

Skrypty eksportu i backupu są samodzielne: tylko czytają bazę (`DATABASE_URL`) i Supabase Storage.
Nie zmieniają schematu ani danych. Wyjątkiem są `backfill_organizations` (sekcja 3) i `add_org_member` (sekcja 4), które zapisują dane tylko z `--apply`.
Wszystkie skrypty uruchamiaj z katalogu `backend/`.

## Ocena potencjału lokalizacji (API, migracja 0005)

Po wdrożonym `0004` uruchom w zatwierdzonym środowisku `alembic upgrade 0005` przed startem
nowego backendu PostgreSQL. Migracja jest addytywna, włącza RLS nowej tabeli bez publicznych
polityk; API wymaga serwerowej roli DB. SQLite lokalnie tworzy tabelę przez ORM przy starcie.
Nie zmienia to wcześniejszej kolejności backfillu organizacji.

`GET /contracts/{id}/location-assessment` tylko czyta; `POST` wymaga roli member/admin
i dokładnie `{"consent":true}`. Tylko dokładne poprawne współrzędne (lub surowe GPS `lat,lng`)
i miasto trafiają do głównego dostawcy LLM. Bez retry, fallbacku, harmonogramu ani regeneracji.
Rezerwacja `pending` jest zatwierdzana przed HTTP; unikalność umowy ogranicza próbę do jednej.
`ready`, `failed` i `pending` są zwracane z cache. Awaria procesu może pozostawić jawne
`pending` bezterminowo. Zmiana wejść/metody daje `stale:true`, ale POST nie ponawia generowania.

To **hipotetyczny potencjał lokalizacji o niskiej pewności**, nie pomiar ruchu ani fizycznej
widoczności. Widoczność wymaga orientacji, oceny przeszkód i inspekcji. Nieznane dane są null.
Koszt za tysiąc jest scenariuszem kosztu **czynszu netto**: czynsz/30*1000/hipotetyczne
dzienne ekspozycje, nie ceną reklamy ani ROI; nie jest dostępny dla stale/niegotowych wyników,
ujemnego/nieznanego czynszu lub niepozytywnego mianownika. Waluta pochodzi z umowy.
Testy używają stubów gateway i izolowanych baz, bez wywołań LLM.

## 0. Skąd eksport bierze plik klienta

Przy każdym uploadzie pliku do importu (`/imports/guess-mapping` i `/imports/guess-mapping-batch`)
backend zapisuje jego oryginał w **prywatnym** buckecie Storage (`IMPORT_ARCHIVE_BUCKET`, domyślnie `client-imports`)
pod `<owner_user_id>/<sha256[:16]>_<nazwa>`. Wskaźnik trafia do `import_sessions.storage_path`
(JSON, klucz `archived_file`), więc schemat bazy się nie zmienia.

Co trzeba mieć:

1. Prywatny bucket `client-imports` (Supabase → Storage → New bucket → wyłącz „Public bucket”). Backend go nie tworzy.
2. `SUPABASE_URL` i prawdziwy `SUPABASE_SERVICE_ROLE_KEY` (nie klucz `sb_publishable_…`) w backendzie na Railway.

Zapis jest „best effort”: jeśli się nie uda, import przebiega normalnie, a w logach pojawia się warning
`import_archive_failed`. Importy zrobione przed tą zmianą nie mają oryginału. Dla nich użyj `--base-file`.

## 1. Miesięczny eksport XLSX dla klienta

Po migracji używaj identyfikatora firmy z `GET /org/me` (`organization.id`, **nie** `user_id`):

```bash
python -m scripts.export_client_xlsx --org-id "$ORG_ID"
```

Umowy i ostatni zakończony import są wybierane wyłącznie z tej organizacji. Eksport wymaga
co najmniej jednego członka. Nie można łączyć `--org-id` z `--owner-id` ani `--client`.
`--month YYYY-MM` określa miesiąc w nazwie pliku, nie filtruje umów. `--name` nadpisuje nazwę firmy.

**Tryb historyczny, przed migracją:** mapowanie `nazwa klienta -> lista owner_user_id` ustaw w zmiennej środowiskowej `BILLBOARDHUB_CLIENTS`
(JSON) albo w pliku `scripts/clients.json`, który nie jest commitowany. Wzór znajdziesz w
`scripts/clients.example.json`.

```bash
python -m scripts.export_client_xlsx --client "Rutkowski Development"
# plik klienta z dysku zamiast archiwum:
python -m scripts.export_client_xlsx --client "Rutkowski Development" --base-file ../Outdoor_2026.xlsx
# bez mapowania:
python -m scripts.export_client_xlsx --owner-id <uuid> --name "Rutkowski Development"
```

Wynik: `exports/<Klient>_<YYYY-MM>.xlsx`. To **oryginalny plik klienta** (ostatni zakończony import,
wszystkie jego arkusze, formuły, formatowanie i komentarze) z czterema dopisanymi arkuszami z niebieską zakładką:

| Arkusz | Zawartość |
| --- | --- |
| `BH info` | data eksportu, plik bazowy (SHA-256), liczby umów, uwagi o ograniczeniach |
| `BH dodane w aplikacji` | umowy bez `source_file_name`, czyli utworzone w aplikacji |
| `BH zmienione po imporcie` | umowy z pliku, których `updated_at` jest późniejsze niż koniec importu + 2 min (zmiana zdjęcia też się liczy) |
| `BH ID i zdjęcia` | wszystkie umowy: `contract_id`, miasto, lokalizacja, `zmiana`, źródło, `photo_path`, `photo_url` |

Arkusze „BH dodane…” i „BH zmienione…” mają kolumny jak w pliku wsadowym (`l.p.` … `koszt za cały okres trwania umowy`),
a dalej `inwestycja`, `koordynaty GPS`, `contract_id`, `owner_user_id`, `photo_path`, `photo_url`,
`created_at` i `updated_at` (czas Europe/Warsaw). Arkusze umów oraz `BH ID i zdjęcia`
zawierają również firmę serwisującą i termin serwisu. Pole `uwagi` zawiera notatki z bazy,
łącznie z treścią `uwagi dot. płatności`, którą import scala.

Bez oryginału (brak archiwum i brak `--base-file`) powstaje plik awaryjny: jeden arkusz `Umowy` z danymi z bazy
i ostrzeżenie na stderr (kod wyjścia `0`). Gdy wskaźnik na oryginał jest, ale nie da się go pobrać lub otworzyć,
plik awaryjny też powstaje, a skrypt kończy się kodem `2`.
Dla klienta z kilkoma `owner_user_id` bazą jest najnowszy zakończony import spośród wszystkich.
Opcja `--require-base` blokuje plik awaryjny i zwraca kod `2`, jeśli nie można użyć oryginału.

Ograniczenia:

- Formuły w oryginalnych arkuszach nie mają zapamiętanych wyników (tak zapisuje openpyxl). Excel przelicza je po otwarciu pliku,
  ale podgląd w poczcie lub na telefonie może pokazać puste komórki.
- Komentarze wątkowe zostają zwykłymi komentarzami. Wykresy, obrazy i slicery mogą nie przenieść się 1:1.
  Skrypt wypisuje to w `BH info` (wiersz „Uwaga”) i na stderr. Oryginał jest w ZIP-ie z backupu.
- Umowy usunięte w aplikacji po imporcie nie są oznaczone w eksporcie; starsze importy mogą nie mieć
  powiązania wiersz → umowa.
- Kolumny niestandardowe dodane w aplikacji i miesięczne kolumny płatności nie są przechowywane w tabeli umów, więc nie trafiają do arkuszy BH.

## 2. Kwartalny pełny backup ZIP

```bash
python -m scripts.backup_full_zip            # --skip-storage, --pg-dump (jeśli pg_dump w PATH)
```

Wynik: `backups/billboardhub_backup_<data>.zip`. Archiwum zawiera:

- `db/<tabela>.json` i `db/<tabela>.csv` ze wszystkimi tabelami domyślnego schematu (`public`), z oryginalnymi ID i kluczami obcymi.
  Kolumny są czytane z bazy, a nie z modeli, więc backup działa także wtedy, gdy baza jest przed migracją lub po niej.
- `storage/<CONTRACT_PHOTO_BUCKET>/<photo_path>` ze zdjęciami umów (na produkcji bucket `Photos`).
- `storage/client-imports/<ścieżka>` z oryginalnymi plikami klienta ze wszystkich importów.
- `manifest.json` z liczbą wierszy oraz wynikiem pobierania zdjęć (`storage`) i plików importu (`import_files`).

Kod wyjścia `2` oznacza niekompletną kopię: części plików ze Storage nie udało się pobrać
albo żądany `--pg-dump` nie był dostępny. Szczegóły są w manifeście. `--skip-storage`
celowo pomija załączniki i nie jest pełnym backupem.

Pobieranie plików wymaga `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` i `CONTRACT_PHOTO_BUCKET` (domyślnie `contract-photos`).
Lokalnie najprościej użyć zmiennych z Railway, bez kopiowania sekretów (mają pierwszeństwo przed `backend/.env`):

```bash
railway run --service "assignments-solution PROD" --environment production -- .venv/bin/python -m scripts.backup_full_zip
```

JSON/CSV nie obejmują schematu `auth` ani definicji tabel. Opcjonalny zrzut `pg_dump` jest
osobnym odczytem bazy i zależy od uprawnień użytkownika; nie należy zakładać, że obejmuje
wszystkie konta Auth, role, ustawienia Supabase czy sekrety. JSON/CSV i `pg_dump` nie są
wspólnym, spójnym migawkowym odczytem, a Storage jest pobierany później. Backup obejmuje tylko
pliki wskazane w rekordach, nie wszystkie obiekty bucketów. Brak plików historycznych, które
nigdy nie zostały zarchiwizowane, nie jest błędem pobierania. Potrzebna jest osobna strategia
odtwarzania Auth i konfiguracji oraz uzgodniony punkt spójności dla bazy i Storage.

ZIP zawiera też dane archiwalne: przechowuj go prywatnie, szyfruj i nie wysyłaj go jako
eksportu firmowego. Konto odczytujące oraz kopia wymagają ograniczonego dostępu i retencji.

### Próba odtworzenia — wyłącznie izolowany cel

1. Najpierw uzgodnij miejsce na kopię i przygotuj **oddzielną** tymczasową instancję PostgreSQL
   z osobnymi poświadczeniami, bez dostępu do produkcyjnej bazy i produkcyjnego Storage.
   Nigdy nie korzystaj z `DATABASE_URL` ani `railway run` usługi produkcyjnej jako celu.
   Zapisz identyfikację celu i niezależnie potwierdź host, port i nazwę bazy przed odtworzeniem.
2. Utwórz nową kopię, sprawdź kod wyjścia, `manifest.json`, CRC ZIP-a oraz brak błędów
   pobierania. Upewnij się, że `pg_dump` faktycznie zawiera potrzebny schemat i dane;
   brak `db/pg_dump.sql` oznacza, że sam JSON/CSV nie jest zrzutem gotowym do odtworzenia.
   Składnię i uprawnienia zrzutu sprawdź na docelowej wersji PostgreSQL; rozszerzenia,
   role i zależności Supabase mogą wymagać osobnego przygotowania.
3. Rozpakuj kopię do prywatnego katalogu testowego i wczytaj zrzut tylko do potwierdzonej,
   pustej bazy testowej z zatrzymywaniem przy pierwszym błędzie. Nie przywracaj do projektu
   produkcyjnego. Rozpakowane załączniki porównaj z manifestem; ewentualny upload wykonuj
   tylko do oddzielnego testowego Storage, nigdy do produkcyjnych bucketów.
4. Porównaj liczby i klucze w tabelach, relacje organizacji, dostęp do reprezentatywnych
   załączników oraz działanie aplikacji w izolacji. Sprawdź odtwarzanie kont i logowania Auth
   osobno; bez tego próba nie dowodzi pełnej odtwarzalności. Odnotuj czas, braki i wynik,
   a następnie bezpiecznie usuń tymczasowe dane zgodnie z uzgodnioną polityką.

## 3. Organizacje: backfill (jednorazowo, potem w razie potrzeby)

Ten skrypt **zapisuje** dane, ale tylko z `--apply`. Domyślnie robi dry run: wykonuje wszystko w transakcji,
wypisuje plan i ją wycofuje. Można go uruchamiać wielokrotnie, bo istniejące członkostwa i ustawione `organization_id` zostają bez zmian.

**Pierwsze wdrożenie dla jednego administratora**: podaj zweryfikowany UUID użytkownika
Supabase Auth i nazwę firmy. Nie zapisuj identyfikatorów klienta ani sekretów w repozytorium.

```bash
python -m scripts.backfill_organizations --org-name "$ORG_NAME" --keep-user-id "$KEEP_USER_ID" --dry-run
```

`--keep-user-id` przenosi dane wybranego profilu do firmy, nadaje mu rolę `admin`, a dane
wszystkich pozostałych właścicieli przypisuje do osobnego archiwum bez członków i zaproszeń.
Nie kasuje ani nie wyłącza kont Supabase Auth. Raport pokazuje oddzielnie liczby wierszy dla
firmy i archiwum. Ponowienie z tym samym zakresem nie duplikuje danych. Inne członkostwa,
zaproszenia, błędny identyfikator lub sprzeczne przypisania blokują ten tryb. Nie używaj go
po dodaniu pracowników. Po utworzeniu archiwum skrypt odmawia powrotu do grupowania profili.

Inne tryby (nie stosować do powyższego wdrożenia):

- Bez `--org-name` użytkownicy są grupowani po `profiles.company_name` (bez różnicy wielkości liter i spacji).
  Użytkownik bez nazwy firmy dostaje własną organizację nazwaną jego e-mailem.
- Z samym `--org-name` **wszystkie** profile trafiają do jednej organizacji. `--admin-email` nie ogranicza listy członków.
- Adminem zostaje najstarszy nowy członek organizacji bez admina, albo osoba z `--admin-email` (istniejące członkostwo zostaje wtedy podniesione do admina).
- Wiersze z `owner_user_id` członka dostają `organization_id`, ale tylko tam, gdzie jest `NULL`.
  Wiersze właścicieli bez profilu zostają puste i są liczone w raporcie („still without organization”).
- Kod `1` oznacza błąd, np. nieznany `--admin-email`, konflikt organizacji albo brak schematu. Wtedy nic nie jest zapisywane.

Wymaga schematu `0002`. Nie uruchamiaj `upgrade head` przed przypisaniem danych.

## 4. Organizacje: dodanie użytkownika i kolejność wdrożenia

Dane (umowy, importy, kolumny własne) są wspólne dla całej organizacji. Kto nie ma członkostwa, dostaje 403
(„not_a_member”). Rola `viewer` tylko czyta, `member` i `admin` mogą też zapisywać, a „usuń wszystkie umowy” może tylko `admin`.

```bash
python -m scripts.add_org_member --email anna@firma.pl --org-name "Rutkowski Development"                  # dry run
python -m scripts.add_org_member --email anna@firma.pl --org-name "Rutkowski Development" --role viewer --apply
python -m scripts.add_org_member --email anna@firma.pl --org-id <uuid> --role member --expires-days 30 --apply
```

- Jeśli istnieje profil z tym e-mailem (osoba już się logowała), skrypt dodaje członkostwo
  albo zmienia rolę, jeśli osoba już jest w tej organizacji.
- Jeśli profilu nie ma, skrypt tworzy zaproszenie (`organization_invites`, domyślnie ważne 14 dni) albo odświeża
  oczekujące zaproszenie. Przy pierwszym logowaniu z tym e-mailem (wielkość liter bez znaczenia) backend sam
  je akceptuje i tworzy członkostwo z rolą z zaproszenia. Nie trzeba wysyłać linku ani tokenu.
- Użytkownik może należeć tylko do jednej organizacji. Członkostwo w innej organizacji jest zgłaszane jako błąd (kod `1`).

Skrypt nie tworzy konta w Supabase Auth i nie wysyła e-maila. Nowe konto zaproś też w panelu
Supabase. Zaproszenia dla kolejnych pracowników twórz dopiero po zakończeniu migracji.

### Kolejność pierwszego wdrożenia

1. Sprawdź docelowy projekt, `DATABASE_URL`, `SUPABASE_URL` (lub `VITE_SUPABASE_URL`),
   `VITE_BACKEND_URL` i wyłączone `ALLOW_DEV_AUTH_HEADERS`. **Nie uruchamiaj DEV na danych PROD**.
   Wyłącz lub odseparuj stare usługi DEV przed zmianą schematu. Push na `main` może automatycznie
   wdrożyć DEV, a na `prod` — PROD. Sprawdź, czy Railway i GitHub Actions nie wdrażają podwójnie.
   Joby DEV w `deploy.yml` są wyłączone do czasu odseparowania środowiska; job Railway PROD jest
   wyłączony, ponieważ wdraża go integracja Railway z GitHubem. Przed ponownym włączeniem DEV
   sprawdź konfigurację obu usług oraz wszystkich uruchamianych ręcznie workflow.
2. Po zgodzie na wdrożenie w Supabase wyłącz „Allow new users to sign up”, zostaw potwierdzanie e-maila.
   Sprawdź wybrane konto administratora. Wstrzymaj zapisy ze wszystkich starych instancji,
   zrób aktualny backup bazy i Storage (sekcja 2). Sprawdź istniejące polityki RLS.
3. Z katalogu `backend/`, wyłącznie na **nieoznaczonej** bazie zgodnej z `0001`:

   ```bash
   alembic current
   alembic stamp 0001
   alembic upgrade 0002
   alembic current
   ```

   Oczekiwane `0002`. Pustą bazę twórz przez `alembic upgrade head`, bez `stamp`.
4. Ustaw `ORG_NAME` i `KEEP_USER_ID`. Wykonaj podgląd z sekcji 3. Porównaj liczby umów i importów
   z danymi wybranego właściciela, sprawdź archiwum i brak wierszy bez organizacji. Po potwierdzeniu:

   ```bash
   python -m scripts.backfill_organizations --org-name "$ORG_NAME" --keep-user-id "$KEEP_USER_ID" --apply
   ```

5. Wdróż backend i frontend obsługujące organizacje. Sprawdź logowanie i `GET /org/me` (admin),
   listę umów, brak rejestracji i odmowę `403` na `/contracts` dla kont bez członkostwa.
   Przed wznowieniem zapisów ponów podgląd **z tymi samymi argumentami**. Jeśli przybyły stare
   wiersze, sprawdź ich pochodzenie, ponów krok 4 i sprawdź podgląd ponownie.
6. Dopiero gdy wszystkie liczniki podglądu wynoszą zero i nie ma starych instancji zapisujących dane:

   ```bash
   alembic upgrade 0003
   alembic check
   ```

   Oczekiwane `No new upgrade operations detected.`. Sprawdź eksport po `--org-id`, dopiero wtedy
   przywróć ruch i dodawaj nowe osoby. Wyłączenie testowych kont Auth to osobna decyzja.

Przy błędzie zatrzymaj wdrożenie i zachowaj blokadę zapisów. Przed `0003` schemat pozwala na
powrót poprzedniej wersji, ale nie zapewnia ona separacji archiwum. Po `0003` stary backend nie
zapisze danych bez `organization_id`: najpierw przywróć zgodność (`alembic downgrade 0002`),
nie usuwaj tabel organizacji. Przed przywróceniem ruchu sprawdź dostęp i uzgodnij ewentualne
odtworzenie kopii, zwłaszcza jeśli po wykonaniu backupu były zapisy.

## Szybka weryfikacja

```bash
python -c "import openpyxl,sys; wb=openpyxl.load_workbook(sys.argv[1]); [print(ws.title, ws.max_row, 'wierszy') for ws in wb]" exports/*.xlsx
python -c "import zipfile,sys; z=zipfile.ZipFile(sys.argv[1]); print('CRC:', z.testzip() or 'OK', len(z.namelist()), 'plików'); print(z.read('manifest.json').decode())" backups/*.zip
```

W eksporcie powinny być wszystkie arkusze klienta (łącznie z `Przeklejki ` ze spacją na końcu) i cztery arkusze `BH …`.
Liczby w `BH info` (umowy w bazie, dodane, zmienione) powinny zgadzać się z liczbą wierszy w arkuszach BH.

## Automatyzacja (1. dzień miesiąca)

Miesięczny job `python -m scripts.monthly_export` wymaga `MONTHLY_EXPORT_ORG_ID`,
`DATABASE_URL`, `SUPABASE_URL` i `SUPABASE_SERVICE_ROLE_KEY`. Zapisuje zweryfikowany XLSX
do prywatnego bucketu `monthly-exports` pod `<org-id>/<YYYY-MM>.xlsx`, a po udanym odczycie
zachowuje ostatnich 12 miesięcznych plików tej organizacji. Błędy eksportu, wysyłki lub
retencji kończą zadanie błędem. Zadanie wymaga zarchiwizowanego oryginału; bez niego nie
wysyła awaryjnego arkusza `Umowy`. To zabezpieczenie działa dopiero po wdrożeniu tej wersji.

Railway Cron: osobny serwis z root directory `backend`, start command
`python -m scripts.monthly_export` i harmonogram `0 6 1 * *` (06:00 UTC). Zmienne usług
przekaż jako referencje, a `MONTHLY_EXPORT_ORG_ID` ustaw na identyfikator organizacji klienta.
Nie podłączaj zadania do organizacji testowej. Bucket musi być prywatny i nie zastępuje
niezależnej kopii zapasowej. Pamiętaj, że wykonywanie crona i Storage może generować koszty.

Railway używa UTC, więc 06:00 UTC przypada o 07:00 lub 08:00 w Polsce zależnie od czasu
letniego. Backup kwartalny pozostaje osobnym zadaniem; `python -m scripts.backup_full_zip`
zapisuje ZIP na efemerycznym dysku i wymaga osobnego trwałego miejsca przechowywania.
Przed włączeniem lub zmianą harmonogramów uzgodnij odbiorcę, kanał dostarczenia, szyfrowane
miejsce poza projektem produkcyjnym, retencję, alertowanie i cykliczną próbę odtworzenia.
