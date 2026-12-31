# BillboardHub

BillboardHub is evolving from a quick mock into a production-ready SaaS for billboard contract management.

## License

This code is published under the **PolyForm Noncommercial License 1.0.0** (see `LICENSE`).
You can use, modify, and share it for noncommercial purposes, but you cannot use it to make money without a separate commercial agreement.

This repository currently contains:

- active UI (TanStack + Vite app in repo root),
- `backend/` (FastAPI + SQLAlchemy async),
- `infra/` (Docker compose and deployment support).

## Production Architecture

- **Frontend**: Vite + TanStack app in repo root
- **Backend**: FastAPI, async SQLAlchemy, PostgreSQL-ready (Supabase in production)
- **Auth**: Supabase Auth (email/password)
- **AI**:
  - GPT-4o-powered Excel header mapping (with robust fallback heuristics)
  - Hubert advisor for signed-in organization members (domain-limited to billboard operations/ROI/location strategy)
  - AI-powered custom contract columns (text/number outputs)

## Key Implemented Flows

### 1) AI Excel Import Wizard

Backend endpoints:

- `POST /imports/guess-mapping` (`.csv`/`.xlsx`)
  - reads with `pandas`
  - sends headers + first 2 rows to GPT-4o (or fallback matcher)
  - stores mapping proposal
- `POST /imports/confirm-mapping`
  - requires user-confirmed mapping
  - validates required targets (`advertiser_name`, `expiry_date`)
  - validates/normalizes rows
  - only then writes contracts to DB

Sheets recognized as ad-replacement service data (for example `Przeklejki`) do not create
rental contracts. After confirmation, the importer matches their locations to organization
contracts and adds the service company and planned date text without overwriting conflicting
values. Unmatched, ambiguous, conflicting, and malformed rows are listed in the import result.
Older imports without a reliable contract link may require manual review; re-import does not
delete existing contracts.

### 2) Auth Mode Contracts

- `GET /contracts` returns the stable contract list
- Payload includes active `custom_columns` and per-contract `custom_values`
- Frontend `/contracts` renders the operational contracts table
- Contracts list includes dynamic AI custom columns and "Nowa kolumna AI" creation flow

### 3) Hubert Advisor (organization members)

- `POST /hubert/ask`
- domain constrained to billboard operations, ROI, pricing, and location strategy
- Auth mode: practical advisory tone with contract-metric explanations and clarifying questions
- Conversations are private, contract context is organization-wide, and demo does not call Hubert.

### 4) Custom AI Columns

- `GET /contracts/custom-columns`
- `POST /contracts/custom-columns`
- New column creation recomputes values for existing contracts
- Results are exposed in `/contracts` list view (`pending` / `computed` / `failed`)

### 5) Location hypotheses and Street View

- Inventory and Map use real surface sizes and billboard types; authenticated map records no
  longer receive fixed, format-based impression counts. Approximate map positions remain
  explicitly approximate and cannot be used for Street View or an LLM assessment.
- For a contract without GPS, a writer can explicitly search its non-confidential address using
  Nominatim, review or correct the result, and confirm the billboard's position. No addresses are
  geocoded automatically or in bulk. Geocoding requires configuration and migration `0006`; see
  [manual geocoding setup and usage](backend/GEOCODING.md).
- Street View opens a Google Maps panorama link for valid stored or parsed coordinates.
  No Maps API key or paid API is needed. Coordinates are sent to Google only when the link is
  opened; panorama availability, orientation and capture date are not verified by BillboardHub.
- `GET /contracts/{id}/location-assessment` only reads the stored assessment.
  A member or administrator can explicitly consent to
  `POST /contracts/{id}/location-assessment` with `{"consent": true}`.
  Only coordinates and city are sent to the configured primary LLM provider, not client
  names, notes, photos, prices or contract identifiers. The call may incur provider charges.
- Each contract has one persisted attempt: `pending`, `ready` or `failed`. Reopening a panel,
  repeated requests and concurrent generation requests do not start another LLM call.
  Provider failures and interrupted pending attempts are explicit; there is no automatic
  retry or fallback provider. A changed location marks the result stale rather than
  silently generating a new estimate. An older ready result without an impression range may
  be replaced once with explicit consent and `{"consent": true, "replace_incomplete": true}`.
- The displayed daily impression figure is the rounded midpoint of an illustrative LLM range.
  It is an **unverified scenario based on assumptions**, not a traffic estimate, forecast or
  physical-visibility inspection. The model may fail to supply a number; an unknown result is
  not replaced with a fabricated fallback. True visibility requires orientation, obstruction
  and inspection data.
- The net-rent scenario uses `monthly net rent / 30 / hypothetical daily impressions * 1000`.
  It uses the contract currency and current rent, and is unavailable for stale hypotheses
  or unknown/negative rent. A zero impression bound leaves the corresponding cost bound
  unknown; a remaining finite bound is shown explicitly as a minimum or maximum.
  It is not advertising revenue, market value, ROI or a recommendation to buy.
- PostgreSQL deployments must apply Alembic revision `0005` before starting the new backend.
  SQLite creates the new table locally. Do not backfill old mock impression values.
  Configure the primary LLM provider before requesting an assessment. Reading existing
  contracts and following Street View links do not require LLM credentials.

## Local Development

### Option A: Docker Compose (recommended)

```bash
docker compose -f infra/docker-compose.yml up --build
```

Services:

- frontend: http://localhost:5173
- backend: http://localhost:8000

### Option B: Run manually

Backend:

```bash
cd backend
python3 -m pip install --user -r requirements.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Frontend:

```bash
npm install
npm run dev:frontend
```

### One-command start (frontend + backend)

From repo root:

```bash
npm run dev:all
```

Additional helper scripts:

```bash
npm run dev:frontend
npm run dev:backend
```

Quality checks:

```bash
npm run lint
npm run lint:backend
npm run test:backend
npm run check
```

Git commit hook (no push) runs automatically via Husky and executes:

- frontend lint (`npm run lint`)
- backend lint (`npm run lint:backend`, Ruff)
- backend tests (`npm run test:backend`, Pytest)

Notes:

- `dev:all` runs the active Vite frontend at `http://localhost:5173` and backend at `http://localhost:8000`.
- In Inventory, open a billboard's details to see the AI location-potential and daily-impression
  hypotheses. Generation requires exact coordinates, a member or admin role, and explicit consent
  to a potentially paid LLM call. These are low-confidence estimates, not measured visibility.
  Restart the backend after updating its code if the assessment endpoint is unavailable.
- Inventory assumes PLN when a contract response has no currency; explicitly supplied currencies
  are preserved.

### Cursor Cloud Agent bootstrap

This repository includes Cloud Agent environment bootstrap config:

- `/.cursor/environment.json` (install hook)
- `/.cursor/scripts/start-agent.sh` (dependency bootstrap)

The bootstrap script ensures:

- Node dependencies are installed via `npm ci` (from `package-lock.json`)
- `backend/.venv/bin/python` exists and is executable in agent environments
- backend Python dependencies are installed from `backend/requirements.txt`

### Supabase MCP for AI agents

`/.mcp.json` registers the hosted Supabase MCP server for GitHub Copilot agents. It is scoped to the BillboardHub project, runs SQL as a read-only Postgres user (`read_only=true`), and only exposes the `database`, `debugging`, and `docs` tool groups. It contains no credentials: on first use, choose **Authenticate** for the `supabase` server and sign in to a Supabase account with access to the project. To allow writes, remove `read_only=true` from the URL only for a deliberate, supervised session.

## Environment Setup

### Backend (`backend/.env`)

Copy from `backend/.env.example` and configure:

- `DATABASE_URL` (Supabase Postgres URL in production)
- `OPENAI_API_KEY`
- `SUPABASE_JWT_SECRET` (verifies HS256 tokens)
- `SUPABASE_URL` (required in production: token `iss` must equal `${SUPABASE_URL}/auth/v1`; RS256/ES256 keys are fetched only from that issuer's JWKS)
- `SUPABASE_JWT_AUDIENCE` (optional, default `authenticated`; the token `aud` must match)
- `ALLOW_DEV_AUTH_HEADERS` (default `false`). When `true`, requests without `Authorization` may act as any user via `x-dev-user-id` / `x-dev-user-email`. Only for local development and tests: `npm run dev:backend` and the pytest suite turn it on. **Never set it in production.**
- `ALLOWED_ORIGINS`

## Supabase (DB + Auth)

1. Create project in Supabase.
2. Enable email/password authentication.
3. Get:
   - project URL
   - anon key
   - JWT secret
   - Postgres connection string
4. Use separate database and Auth projects for DEV and PROD. Check each frontend's `VITE_BACKEND_URL`.
5. Run Alembic before starting PostgreSQL-backed services. For existing data, follow the
   [organization release checklist](backend/scripts/README.md#4-organizacje-dodanie-użytkownika-i-kolejność-wdrożenia).
   RLS blocks direct browser access; FastAPI checks membership and roles. Only SQLite auto-creates tables.

### Access / accounts

Access is invite-only. The frontend has no self-registration; accounts are created by an administrator
(Supabase dashboard → Authentication → Users → Invite). In production, disable
**Authentication → Sign In / Providers → "Allow new users to sign up"** — hiding the UI alone is not a
security boundary. The public demo runs purely on mock data and never calls the backend (Hubert and
Excel import are available only after login).
The Supabase invitation does not itself grant portfolio access. Use `scripts.add_org_member` for the
organization and role. Keep email verification enabled.

## Railway (FastAPI backend)

1. Create a new Railway service from this repository.
2. Set root directory to `backend`.
3. Set environment variables from `backend/.env.example`.
4. Use start command:
   - `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
5. Attach Supabase Postgres URL as `DATABASE_URL`.
6. Set `ALLOWED_ORIGINS` to your Vercel frontend URL.

### Branch mapping currently used (Railway Auto Deploy enabled)

If you keep Railway Auto Deploy enabled (no manual toggling required):

- DEV backend service should track branch `main`
- PROD backend service should track branch `prod`

In this mode, a push to `main` deploys DEV and a push to `prod` deploys PROD directly from Railway's Git integration.

## Frontend deployment

Deploy the root Vite app to your preferred static host (Cloudflare Pages, Netlify, Vercel static).
Set backend URL env var according to `src/lib/backend-auth.ts` / Vite env usage.

## GitHub Automation (CI/CD)

This repo now includes GitHub Actions workflows:

- `/.github/workflows/ci.yml`
  - runs on PRs and pushes
  - backend: install deps, `python -m compileall app`, `pytest -q`
  - frontend: `npm ci`, `npm run lint`, `npm run build`
- `/.github/workflows/deploy.yml`
  - runs on push to `main` and `prod` (and manual dispatch)
  - deploys backend to Railway DEV on `main`
  - deploys backend to Railway PROD on `prod`
  - deploys frontend to configured static host **if** host secrets are present
  - for urgent production hotfixes, a small commit on `prod` triggers direct PROD deploy
> Note: if Railway Auto Deploy is enabled and Railway GitHub Action deploy secrets are also configured, you can get duplicate deployments (one from Railway Git integration and one from Actions).

### Required GitHub Secrets

For Railway auto-deploy:

- `RAILWAY_TOKEN`
- `RAILWAY_SERVICE_ID_DEV` (used for branch `main`)
- `RAILWAY_SERVICE_ID_PROD` (used for branch `prod`)

For frontend auto-deploy: set host-specific secrets used by your workflow.

If secrets are missing, deploy jobs are skipped safely.

## Free-Tier Practical Plan (single-user demo)

For your current stage (demo + likely one user), this setup is realistic on free tiers:

- **Supabase Free**: DB + Auth
- **Railway**: backend service (watch monthly usage limits/sleep behavior)
- **Static frontend host**: Vite build output

Recommended rollout:

1. Configure Supabase project and env values.
2. Deploy backend on Railway once manually to verify env wiring.
3. Deploy frontend static build once manually.
4. Add the GitHub secrets above.
5. Merge to `main` for DEV deploys and merge to `prod` for PROD deploys.

Important: free tiers can throttle/sleep; acceptable for demo but not for strict uptime SLAs.

## Notes

The active app lives in the repository root (`src/`) with backend in `backend/`.
