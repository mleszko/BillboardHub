# BillboardHub Database Schema (Supabase Postgres)

This is the initial schema proposal for approval before implementation.  
Design priorities: **Auth Mode stability**, auditability of imports, and strict separation of **Demo Mode** capabilities.

## 1) Core Principles

- Supabase Auth remains the source of truth for authentication (`auth.users`).
- Application data lives in `public` schema and references `auth.users.id`.
- Business data is shared per organization: every table with `owner_user_id` also has `organization_id`
  (FK `fk_<table>_organization_id` → `organizations.id`, index `ix_<table>_organization_id`), and the API
  filters by the caller's `organization_id` (section 3.10). `owner_user_id` now means "created by".
  Exception: Hubert conversations/messages are private (filtered by `owner_user_id` AND `organization_id`).
  Existing rows are filled by `scripts/backfill_organizations.py`; Alembic `0003` makes the column NOT NULL (section 3.11).
- AI import flow is fully traceable: upload -> guessed mapping -> user-confirmed mapping -> imported rows.
- Demo features are isolated in dedicated tables and can be disabled by mode.

---

## 2) Enum Types

```sql
-- Contract lifecycle
CREATE TYPE contract_status AS ENUM ('draft', 'active', 'expiring_soon', 'expired', 'terminated');

-- Billboard medium/type
CREATE TYPE billboard_type AS ENUM ('classic', 'citylight', 'led', 'backlight', 'other');

-- Import process state
CREATE TYPE import_status AS ENUM ('uploaded', 'mapped', 'confirmed', 'processing', 'completed', 'failed', 'cancelled');

-- Per-row import state
CREATE TYPE import_row_status AS ENUM ('pending', 'valid', 'invalid', 'imported');

-- Application runtime mode marker
CREATE TYPE app_mode AS ENUM ('auth', 'demo');
```

---

## 3) Tables

## 3.1 `profiles`

App-level profile attached to Supabase-authenticated users.

```sql
CREATE TABLE profiles (
  user_id UUID PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
  email TEXT NOT NULL,
  full_name TEXT,
  company_name TEXT,
  preferred_mode app_mode NOT NULL DEFAULT 'auth',
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

Indexes:

- `profiles_email_idx` on `(email)`

---

## 3.2 `contracts`

Canonical billboard contract records for production usage.

```sql
CREATE TABLE contracts (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  owner_user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,

  -- External/source identity
  source_file_name TEXT,
  source_row_number INT,

  -- Core business fields
  contract_number TEXT,
  advertiser_name TEXT NOT NULL,
  property_owner_name TEXT,
  billboard_code TEXT,
  billboard_type billboard_type NOT NULL DEFAULT 'other',
  location_address TEXT,
  city TEXT,
  latitude NUMERIC(9,6),
  longitude NUMERIC(9,6),
  start_date DATE,
  expiry_date DATE NOT NULL,
  monthly_rent_net NUMERIC(12,2),
  monthly_rent_gross NUMERIC(12,2),
  currency TEXT NOT NULL DEFAULT 'PLN',
  vat_rate NUMERIC(5,2),
  contract_status contract_status NOT NULL DEFAULT 'draft',
  notes TEXT,

  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

Indexes:

- `contracts_owner_idx` on `(owner_user_id)`
- `contracts_expiry_idx` on `(owner_user_id, expiry_date)`
- `contracts_status_idx` on `(owner_user_id, contract_status)`
- `contracts_city_idx` on `(owner_user_id, city)`

Suggested unique constraint (optional, based on data cleanliness):

- `(owner_user_id, contract_number)` where `contract_number IS NOT NULL`

---

## 3.3 `import_sessions`

One uploaded file and its processing lifecycle.

```sql
CREATE TABLE import_sessions (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  owner_user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,

  original_file_name TEXT NOT NULL,
  file_type TEXT NOT NULL, -- csv/xlsx
  storage_path TEXT,       -- optional pointer if stored in Supabase Storage/S3
  status import_status NOT NULL DEFAULT 'uploaded',

  total_rows INT,
  valid_rows INT,
  invalid_rows INT,
  imported_rows INT,

  llm_model TEXT,          -- e.g., gpt-4o
  llm_prompt_version TEXT, -- prompt tracking for reproducibility
  error_message TEXT,

  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  completed_at TIMESTAMPTZ
);
```

Indexes:

- `import_sessions_owner_idx` on `(owner_user_id, created_at DESC)`
- `import_sessions_status_idx` on `(owner_user_id, status)`

---

## 3.4 `import_column_mappings`

Stores AI proposal and user-confirmed mapping per session.

```sql
CREATE TABLE import_column_mappings (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  import_session_id UUID NOT NULL REFERENCES import_sessions(id) ON DELETE CASCADE,
  owner_user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,

  source_column_name TEXT NOT NULL,     -- e.g., "Data_wygasnięcia"
  target_field_name TEXT,               -- e.g., "expiry_date"
  guessed_confidence NUMERIC(5,4),      -- 0.0000 - 1.0000
  guessed_rationale TEXT,
  transform_hint TEXT,                  -- e.g., "dd.mm.yyyy"
  is_required_target BOOLEAN NOT NULL DEFAULT FALSE,

  confirmed_by_user BOOLEAN NOT NULL DEFAULT FALSE,
  user_override BOOLEAN NOT NULL DEFAULT FALSE,

  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

Indexes:

- `import_mappings_session_idx` on `(import_session_id)`
- `import_mappings_owner_idx` on `(owner_user_id, import_session_id)`

Constraint:

- unique `(import_session_id, source_column_name)`

---

## 3.5 `import_rows`

Row-level normalized payload, validation state, and import trace.

```sql
CREATE TABLE import_rows (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  import_session_id UUID NOT NULL REFERENCES import_sessions(id) ON DELETE CASCADE,
  owner_user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,

  source_row_number INT NOT NULL,
  raw_payload JSONB NOT NULL,           -- original row as parsed from file
  normalized_payload JSONB,             -- mapped payload candidate
  validation_errors JSONB,              -- array/object of field errors
  status import_row_status NOT NULL DEFAULT 'pending',

  contract_id UUID REFERENCES contracts(id) ON DELETE SET NULL,

  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

Indexes:

- `import_rows_session_idx` on `(import_session_id, source_row_number)`
- `import_rows_status_idx` on `(import_session_id, status)`

Constraint:

- unique `(import_session_id, source_row_number)`

---

## 3.6 `hubert_conversations`

Conversation thread metadata for Hubert advisor (supports `auth` and `demo` mode).

```sql
CREATE TABLE hubert_conversations (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  owner_user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  mode app_mode NOT NULL DEFAULT 'demo',
  title TEXT,
  system_prompt_version TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

Indexes:

- `hubert_conversations_owner_idx` on `(owner_user_id, created_at DESC)`

Rule:

- Application layer can apply mode-specific policies while persisting both `auth` and `demo`.

---

## 3.7 `hubert_messages`

Message log for Hubert chat sessions (`auth` and `demo` conversations).

```sql
CREATE TABLE hubert_messages (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  conversation_id UUID NOT NULL REFERENCES hubert_conversations(id) ON DELETE CASCADE,
  owner_user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  role TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
  content TEXT NOT NULL,
  token_usage_input INT,
  token_usage_output INT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

Indexes:

- `hubert_messages_conversation_idx` on `(conversation_id, created_at)`

---

## 3.8 `contract_custom_columns`

User-defined AI-computed columns for contracts list analysis.

```sql
CREATE TABLE contract_custom_columns (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  owner_user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  prompt_template TEXT NOT NULL,
  output_type TEXT NOT NULL CHECK (output_type IN ('text', 'number')),
  is_active BOOLEAN NOT NULL DEFAULT TRUE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

Indexes:

- `contract_custom_columns_owner_idx` on `(owner_user_id, created_at DESC)`

---

## 3.9 `contract_custom_values`

Computed values for each active custom AI column per contract row.

```sql
CREATE TABLE contract_custom_values (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  owner_user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  contract_id UUID NOT NULL REFERENCES contracts(id) ON DELETE CASCADE,
  column_id UUID NOT NULL REFERENCES contract_custom_columns(id) ON DELETE CASCADE,
  status TEXT NOT NULL CHECK (status IN ('pending', 'computed', 'failed')),
  value_text TEXT,
  value_number NUMERIC(14,4),
  value_json JSONB,
  error_message TEXT,
  computed_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  UNIQUE (contract_id, column_id)
);
```

Indexes:

- `contract_custom_values_owner_idx` on `(owner_user_id)`
- `contract_custom_values_contract_idx` on `(contract_id)`
- `contract_custom_values_column_idx` on `(column_id)`

---

## 3.10 `organizations`, `organization_members`, `organization_invites`

Company accounts with roles (`admin` / `member` / `viewer`, stored as `VARCHAR(20)` + CHECK, not a native enum).

```sql
CREATE TABLE organizations (
  id VARCHAR(36) PRIMARY KEY,
  name VARCHAR(200) NOT NULL,
  created_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE organization_members (
  id VARCHAR(36) PRIMARY KEY,
  organization_id VARCHAR(36) NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
  user_id VARCHAR(64) NOT NULL,           -- profiles.user_id / auth.users.id
  role VARCHAR(20) NOT NULL CHECK (role IN ('admin', 'member', 'viewer')),
  created_at TIMESTAMPTZ NOT NULL,
  CONSTRAINT uq_organization_members_user_id UNIQUE (user_id)  -- v1: one organization per user
);

CREATE TABLE organization_invites (
  id VARCHAR(36) PRIMARY KEY,
  organization_id VARCHAR(36) NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
  email VARCHAR(320) NOT NULL,
  role VARCHAR(20) NOT NULL CHECK (role IN ('admin', 'member', 'viewer')),
  token_hash VARCHAR(64) NOT NULL UNIQUE,  -- SHA-256 hex; the plain token is never stored
  expires_at TIMESTAMPTZ NOT NULL,
  accepted_at TIMESTAMPTZ,
  created_by_user_id VARCHAR(64) NOT NULL,
  created_at TIMESTAMPTZ NOT NULL
);
```

Indexes: `ix_organization_members_organization_id`, `ix_organization_invites_organization_id`, `ix_organization_invites_email`.

The all-zero UUID is reserved for the sealed legacy archive. CHECK constraints on both
`organization_members` and `organization_invites` disallow that organization. The initial
`--keep-user-id` backfill gives only the selected profile an admin membership in the named company;
all other owners' rows go to the archive without deleting Auth users or granting them access.

API: `GET /org/me` returns `{user_id, role, organization: {id, name, created_at}}`, or 404 without a membership.
Backend dependencies (`app.core.membership`):

- `get_current_membership`: any role, used for reads. Returns 403 with a `not_a_member: …` detail without a membership.
- `require_writer` (`admin`, `member`): all writes (contracts, photos, custom columns, imports). A viewer gets 403 `read_only: …`.
- `require_admin`: `DELETE /contracts` (delete the whole organization portfolio).
- `require_role(*roles)`: generic factory for the above.

Access rules:

- All `/contracts`, `/contracts/custom-columns` and `/imports` queries filter by `organization_id`.
- Writes set `owner_user_id` (current user) and `organization_id` server-side. Client-sent values are ignored.
- Hubert (`POST /hubert/ask`) is open to every role, including viewer. Its portfolio context is organization-wide.
  Conversations are private: a foreign `conversation_id` returns 404.

Invites: when a logged-in user has no membership, the first request auto-accepts the newest invite where:

- the e-mail matches case-insensitively (the e-mail comes from the verified Supabase token);
- it is not yet accepted;
- it is not expired.

It creates the membership with the invite role and sets `accepted_at`. Invites/memberships are created by
`scripts/add_org_member.py` (see `backend/scripts/README.md`, section 4).

Import is merge-only. Rows from an import update/create contracts in the organization, and nothing is deleted.
The ex-"source of truth" sync that deleted contracts missing from the file was removed. A future "replace" mode must be
admin-only with a dry-run preview. Re-import rules:

- Empty cells / placeholders never overwrite existing values.
- A row matching several contracts on its strongest key is skipped and reported (`ambiguous_rows`).
  Exception: one of them was imported from the same file + row number.

---

## 3.11 Migrations (Alembic)

`backend/alembic.ini` + `backend/migrations/` (async, URL from `DATABASE_URL`; override with `alembic -x dburl=...`).

- `0001` baseline = schema on `main` before organizations. Only fresh databases run it; existing ones are stamped.
- `0002` expand = the organization tables + nullable `organization_id` columns, archive constraints
  and PostgreSQL RLS on all application tables and the version table.
- `0003` enforce = `organization_id NOT NULL` on the 8 tenant tables. It refuses to run (clear error, nothing changed)
  while any row has `organization_id IS NULL`. The ORM models match `0003`.

PostgreSQL startup **does not run DDL**. It refuses to start if any application table is missing
or lacks RLS. Only local SQLite retains `create_all` and legacy ALTERs.
For an existing, unversioned Supabase database confirmed to match `0001`, once:

```bash
cd backend
alembic stamp 0001        # "this DB already has the baseline"
alembic upgrade 0002      # stop before 0003 to assign existing rows
alembic current           # expect 0002
```

For a fresh empty database, use `alembic upgrade head` instead of stamping it.
For an existing portfolio, back up **before** the commands above, then follow the scoped
[release procedure](backend/scripts/README.md#4-organizacje-dodanie-użytkownika-i-kolejność-wdrożenia).
Run `alembic check` only at head, after `0003`.

---

## 4) Target Fields for AI Mapping (Canonical Import Schema)

The LLM Guesser should map source columns into this canonical field set:

- `contract_number`
- `advertiser_name` _(required)_
- `property_owner_name`
- `billboard_code`
- `billboard_type`
- `location_address`
- `city`
- `latitude`
- `longitude`
- `start_date`
- `expiry_date` _(required)_
- `monthly_rent_net`
- `monthly_rent_gross`
- `currency`
- `vat_rate`
- `notes`

Any unknown or unmapped source columns should remain in `raw_payload` for audit.

---

## 5) PostgreSQL access

FastAPI connects with a trusted server-side role that owns the tables or bypasses RLS.
The browser uses Supabase Auth, **not** direct Data API access to application tables.
`0002` enables RLS without creating client policies. Review any pre-existing policies separately:
enabling RLS does not remove them. Organization and private conversation checks are enforced by FastAPI.

---

## 6) Data Flow Summary for Import Wizard

1. User uploads file -> create `import_sessions` row (`status='uploaded'`).
2. Backend samples header + first 2 rows via pandas.
3. GPT-4o returns mapping proposal -> saved in `import_column_mappings` (`confirmed_by_user=false`).
4. User edits/confirms mapping.
5. Backend validates mapped rows -> `import_rows` with per-row statuses/errors.
6. Only confirmed + valid rows become `contracts`.
7. `import_sessions` counters/status updated to `completed` or `failed`.

---

## 7) Open Decisions for Next Step

- Team accounts: queries are organization-scoped (section 3.10). Still open: invite/member management UI, import "replace" mode
  (admin-only, dry-run preview).
- Whether geospatial indexing (PostGIS) is needed now or in demo phase.
- Whether contract financials should split into separate normalized value tables.
