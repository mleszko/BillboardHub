# Manual contract geocoding

This is opt-in per request. No import, scheduled task, autocomplete, or bulk job calls
the geocoder. Before enabling the UI, warn that the address and city are sent to a
third party and must not contain confidential or personal data. Require a deliberate
click and fresh consent for each search. Client names and other contract fields are
never sent. Results may be ambiguous and must be reviewed; an empty list means no match.
Display the provider's required OpenStreetMap attribution with results.

Set `GEOCODING_USER_AGENT` to an identifying application name/version **and contact**
(for example `BillboardHub/1.0 ops@example.org` using your real contact). It defaults
to empty, which disables searches. `GEOCODING_ENDPOINT` defaults to
`https://nominatim.openstreetmap.org/search` and may be changed to another
Nominatim-compatible `/search` endpoint. HTTPS is required, including locally. Operators
must review the selected provider's usage and privacy policies. Do not configure
credentials or sensitive information in the endpoint URL.

Apply Alembic revision `0006` through the normal deployment process before enabling
the feature. PostgreSQL's backend database role must be able to access the two new
RLS-protected backend-only tables and use advisory locks. All application workers
must share that database; requests are serialized with a PostgreSQL advisory lock and
durable DB timestamps, including a one-second minimum after a request completes.
Busy or rate-limited requests return 429 rather than sleeping. SQLite is for local
development/tests: all workers must share the same file and the adjacent
`.geocode.lock` file on a filesystem supporting cross-process `flock`; do not delete
or replace that lock file while workers run. In-memory SQLite is not supported.

Successful results, including empty results, are cached for 30 days per organization,
endpoint and exact city/address; expired entries are removed on a later cache miss.
The key is a digest, but cached labels may themselves contain address information:
protect database backups and access accordingly. Failed requests are not cached.

## API (writer role, organization scoped)

* `POST /contracts/{id}/geocode` with JSON `{"consent": true}`. Consent must be
  the boolean `true` for that click. Searches only the stored nonempty city and
  address, and rejects any existing coordinate or parseable raw GPS. Success:
  `{"city":"...","address":"...","candidates":[{"latitude":1.0,"longitude":2.0,"label":"..."}]}`.
  The snapshot can become stale while the provider responds.
* `POST /contracts/{id}/geocode/confirm` with
  `{"city":"...","address":"...","latitude":1.0,"longitude":2.0}`. Send the exact
  snapshot from the search and a user-selected or corrected finite point. The server
  rechecks the address and all coordinates under a write lock, then saves both with
  provenance and returns the standard contract object. It never replaces existing GPS.

Both endpoints return 404 for another organization's contract and 403 for viewers.
Invalid input/missing consent returns 422, stale address or existing GPS returns 409,
rate limiting returns 429 with `Retry-After`, an unavailable or malformed provider
returns 502, and missing geocoder configuration returns 503. Coordinate provenance is
removed on subsequent manual coordinate edits. Changing the address clears previously
confirmed coordinates, including when a full-form update echoes the old coordinates;
legacy/manual GPS is not cleared by address edits. Import merges follow the same rules.

Provider and configuration failures emit `geocoding_provider_failure` or
`geocoding_config_failure` warnings with fixed reason codes and, for provider HTTP
errors, the status code. They contain no request URL, address, response body, or
credentials. Transport request logging is suppressed only for geocoding calls.
