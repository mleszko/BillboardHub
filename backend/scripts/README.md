# Export i backup (CLI)

Skrypty eksportu i backupu są samodzielne: tylko czytają bazę (`DATABASE_URL`) i Supabase Storage.
Nie zmieniają schematu ani danych. Wyjątkiem są `backfill_organizations` (sekcja 3) i `add_org_member` (sekcja 4), które zapisują dane tylko z `--apply`.
Wszystkie skrypty uruchamiaj z katalogu `backend/`.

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

Mapowanie `nazwa klienta -> lista owner_user_id` ustaw w zmiennej środowiskowej `BILLBOARDHUB_CLIENTS`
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
`created_at` i `updated_at` (czas Europe/Warsaw). Pole `uwagi` zawiera notatki z bazy,
łącznie z treścią `uwagi dot. płatności`, którą import scala.

Bez oryginału (brak archiwum i brak `--base-file`) powstaje plik awaryjny: jeden arkusz `Umowy` z danymi z bazy
i ostrzeżenie na stderr (kod wyjścia `0`). Gdy wskaźnik na oryginał jest, ale nie da się go pobrać lub otworzyć,
plik awaryjny też powstaje, a skrypt kończy się kodem `2`.
Dla klienta z kilkoma `owner_user_id` bazą jest najnowszy zakończony import spośród wszystkich.

Ograniczenia:

- Formuły w oryginalnych arkuszach nie mają zapamiętanych wyników (tak zapisuje openpyxl). Excel przelicza je po otwarciu pliku,
  ale podgląd w poczcie lub na telefonie może pokazać puste komórki.
- Komentarze wątkowe zostają zwykłymi komentarzami. Wykresy, obrazy i slicery mogą nie przenieść się 1:1.
  Skrypt wypisuje to w `BH info` (wiersz „Uwaga”) i na stderr. Oryginał jest w ZIP-ie z backupu.
- Umowy usunięte w aplikacji po imporcie nie są oznaczone, bo import nie zapisuje powiązania wiersz → umowa.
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

Kod wyjścia `2` oznacza, że ZIP powstał, ale części plików ze Storage nie udało się pobrać. Szczegóły są w manifeście.

Pobieranie plików wymaga `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` i `CONTRACT_PHOTO_BUCKET` (domyślnie `contract-photos`).
Lokalnie najprościej użyć zmiennych z Railway, bez kopiowania sekretów (mają pierwszeństwo przed `backend/.env`):

```bash
railway run --service "assignments-solution PROD" --environment production -- .venv/bin/python -m scripts.backup_full_zip
```

Backup nie obejmuje schematu `auth` Supabase (kont użytkowników). Supabase obsługuje go własnymi backupami.

## 3. Organizacje: backfill (jednorazowo, potem w razie potrzeby)

Ten skrypt **zapisuje** dane, ale tylko z `--apply`. Domyślnie robi dry run: wykonuje wszystko w transakcji,
wypisuje plan i ją wycofuje. Można go uruchamiać wielokrotnie, bo istniejące członkostwa i ustawione `organization_id` zostają bez zmian.

```bash
python -m scripts.backfill_organizations                                  # dry run
python -m scripts.backfill_organizations --org-name "Rutkowski Development" --admin-email szef@firma.pl
python -m scripts.backfill_organizations --org-name "Rutkowski Development" --admin-email szef@firma.pl --apply
```

- Bez `--org-name` użytkownicy są grupowani po `profiles.company_name` (bez różnicy wielkości liter i spacji).
  Użytkownik bez nazwy firmy dostaje własną organizację nazwaną jego e-mailem.
- Z `--org-name` wszystkie profile trafiają do jednej organizacji.
- Adminem zostaje najstarszy nowy członek organizacji bez admina, albo osoba z `--admin-email` (istniejące członkostwo zostaje wtedy podniesione do admina).
- Wiersze z `owner_user_id` członka dostają `organization_id`, ale tylko tam, gdzie jest `NULL`.
  Wiersze właścicieli bez profilu zostają puste i są liczone w raporcie („still without organization”).
- Kod `1` oznacza błąd, np. nieznany `--admin-email`, konflikt organizacji albo brak schematu. Wtedy nic nie jest zapisywane.

Wymaga schematu `0002`, czyli jednego startu aplikacji albo `alembic upgrade head` (zob. `DATABASE_SCHEMA.md`, sekcja 3.11).
Przed `--apply` na produkcji zrób backup (`python -m scripts.backup_full_zip`).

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

Kolejność wdrożenia współdzielenia danych (PR2):

1. Backup: `python -m scripts.backup_full_zip`.
2. `python -m scripts.backfill_organizations --org-name "…" --admin-email … --apply` (sekcja 3).
   Bez tego obecni użytkownicy po wdrożeniu dostaną 403.
3. Wdrożenie backendu i frontendu. Od teraz każdy zapis ustawia `organization_id`.
4. Ponownie `python -m scripts.backfill_organizations --org-name "…" --apply`. Uzupełnia wiersze zapisane
   przez starą wersję między krokiem 2 a 3; dry run powinien pokazać 0 wierszy „still without organization”.
5. `alembic upgrade 0003` (`organization_id NOT NULL`). Migracja przerywa się z jasnym komunikatem, jeśli zostały
   wiersze bez organizacji. Nie jest wykonywana przy starcie aplikacji.

## Szybka weryfikacja

```bash
python -c "import openpyxl,sys; wb=openpyxl.load_workbook(sys.argv[1]); [print(ws.title, ws.max_row, 'wierszy') for ws in wb]" exports/*.xlsx
python -c "import zipfile,sys; z=zipfile.ZipFile(sys.argv[1]); print('CRC:', z.testzip() or 'OK', len(z.namelist()), 'plików'); print(z.read('manifest.json').decode())" backups/*.zip
```

W eksporcie powinny być wszystkie arkusze klienta (łącznie z `Przeklejki ` ze spacją na końcu) i cztery arkusze `BH …`.
Liczby w `BH info` (umowy w bazie, dodane, zmienione) powinny zgadzać się z liczbą wierszy w arkuszach BH.

## Automatyzacja (1. dzień miesiąca)

Włącz ją dopiero po pierwszym prawdziwym imporcie klienta. Wcześniej eksport nie ma oryginału i zrobi plik awaryjny.

Railway Cron to najprostsza opcja, bo zmienne bazy i Supabase są już w projekcie:

1. W projekcie Railway dodaj nowy serwis z tego samego repo, z root directory `backend`.
2. Ustaw Cron Schedule na `0 6 1 * *` (06:00 UTC, 1. dnia miesiąca).
3. Ustaw Start Command na `python -m scripts.export_client_xlsx --client "Rutkowski Development"`.
4. Skopiuj zmienne `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` i `CONTRACT_PHOTO_BUCKET` jako referencje z serwisu backendu.
   Dodaj też `BILLBOARDHUB_CLIENTS`.
5. Backup kwartalny ustaw w osobnym serwisie z harmonogramem `0 7 1 1,4,7,10 *`.
   Start Command: `python -m scripts.backup_full_zip`.

Kontener crona ma efemeryczny dysk. Wynik trzeba od razu wysłać, np. mailem albo do bucketu.
Możesz też uruchomić workflow GitHub Actions z `schedule: cron` i zapisać pliki przez `actions/upload-artifact`.
Pamiętaj, że to dane klienta i powinny trafić do prywatnego, ograniczonego miejsca.
