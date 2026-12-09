# Creator and campaign module — Milestone 3 draft

FR-03, FR-04, FR-05, FR-17, NFR-04; Q-02 and Q-03 from Milestone 2.
Existing schema and seed files are unchanged. Requires PostgreSQL and psycopg 3.

## Run constraint tests
From repository root, against a disposable development database already initialized with schema.sql:

```sh
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/tests/creators_campaigns_tests.sql
```
Fixtures are rolled back; sequences may advance. Test passwords are dummy strings, not login credentials.

## Run preliminary performance benchmark
Use a separate empty benchmark database, initialize it with the existing schema.sql, then:

```sh
python -m pip install 'psycopg[binary]' faker bcrypt
python db/seed.py --scale 10
python db/benchmarks/campaign_search_benchmark.py
```
DATABASE_URL must point to that separate database. Do not reset a shared database. The benchmark checks 20 queries against exactly 10,000 campaigns. It measures SQL plus driver fetch, not Flask request latency; final NFR-04 verification must measure actual Flask requests and document hardware, software and results. No measurements are claimed yet.

## Integration
Repository functions accept a psycopg connection and authenticated IDs. Flask must enforce session role, active account, CSRF, validation and transaction commit/rollback, translate errors to appropriate responses, and prevent guests from invoking brand-only search. For close/reopen and application/invitation acceptance/creation, coordinate with the matching module: lock the campaign row first and check its current status inside the same transaction. This is needed to prevent new pending requests racing with closure. Public profile and search queries deliberately omit email and password hashes. Search pages contain at most 20 rows. SQL files contain psycopg placeholders and are not directly executable in pgAdmin. No Flask routes or UI are included yet. Constraint tests and runtime queries need execution on PostgreSQL before claiming they pass.

## Validation Results - December 2, 2026

### Test Environment
- Operating system: macOS ARM64
- Python: 3.9.6
- PostgreSQL: 16.16
- Database: teamsql_benchmark

### Dataset
- Campaigns: 10,000
- Creators: 5,000
- Brands: 1,000
- Creator-niche relationships: 10,020

### Test Results

| Test Suite | Passed | Total |
|---|---:|---:|
| Database constraint tests | 11 | 11 |
| SQL performance benchmark | 20 | 20 |
| Search smoke tests | 4 | 4 |
| CRUD smoke tests | 6 | 6 |

### Performance Results (NFR-04)
- Fastest query: 1.7 ms
- Slowest query: 66 ms
- Queries completed within 1 second: 20/20
- Preliminary database-level benchmark: PASS

### CRUD Validation
- Creator profile update: PASS
- Campaign creation: PASS
- Campaign update: PASS
- Campaign closing: PASS
- Campaign reopening: PASS
- Campaign deletion: PASS

### Remaining Work
- Flask route integration
- Authentication and authorization integration
- Comprehensive filtering and business-rule tests
- Final server-side request performance testing

The benchmark includes database-driver execution and result
fetching, but excludes Flask request processing.
