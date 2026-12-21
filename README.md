# team-sql-2026-project
BBF 302E Database Systems – Creator–Brand Collaboration Platform (Flask, PostgreSQL, raw SQL)

Python + Flask, PostgreSQL 16, psycopg 3. All database access is raw, parameterized SQL (no ORM, no SQLite).

## Prerequisites

Python 3.9 or newer with pip, PostgreSQL 16 (`psql` and `createdb` on the PATH, or pgAdmin), Git.

## Run it (Windows PowerShell)

```powershell
# 0. Get the code
git clone https://github.com/erdemhasbek/team-sql-2026-project.git
cd team-sql-2026-project

# 1. Create an empty database (or create "teamsql" in pgAdmin)
createdb -U postgres teamsql

# 2. Create the 13 tables
psql -U postgres -d teamsql -f schema.sql

# 3. Install the Python packages
pip install -r requirements.txt

# 4. Connection settings: copy .env.example to .env, put your password into DATABASE_URL and a
#    private random SECRET_KEY (the app does not start with the placeholder). Generate one with:
#    python -c "import secrets; print(secrets.token_hex(32))"
copy .env.example .env

# 5. Load the sample data (28,952 rows; same data on every run).
#    seed.py reads DATABASE_URL from the environment, not from .env:
$env:DATABASE_URL = "postgresql://postgres:PASSWORD@localhost:5432/teamsql"
python seed.py               # or: python seed.py --reset   to delete everything and reload

# 6. Start the web app, then open http://127.0.0.1:5000
python app.py
```

Test accounts (password `Test1234!`): `admin1@teamsql.com` … `admin5@teamsql.com`,
`brand1@example.com` …, `creator1@example.com` …

A database created before 21 December 2026 has no guard triggers yet: run `schema.sql` again (it drops
and recreates every table) and then `python seed.py`.

Set `FLASK_DEBUG=1` in `.env` only on your own machine; the demo runs with debug off.

## Repository layout

```
app.py                 Flask entry point (app factory, error pages)
db.py                  PostgreSQL connection per request (Istanbul time zone) + query helpers, pagination
security.py            login state (g.user), login_required / role_required, CSRF check
routes/                one blueprint per member; routes/__init__.py lists them
templates/, static/    Jinja2 pages and the shared CSS
schema.sql             CREATE TABLE statements for all 13 tables (+ trigger, indexes)
seed.py                sample data generator (Faker, fixed seed)
seed_niches.sql        the fixed niche list on its own
db/crud/               raw SQL CRUD operations per member
db/queries/            complex queries (Q-01 … Q-07) and SQL repository modules
db/tests/              constraint tests, Flask tests, NFR checks
db/benchmarks/         NFR-04 search benchmark
db/migrations/         updates for databases created with an older schema.sql
```

## Tests

Constraint tests run on any database created with `schema.sql`; Flask tests and NFR checks need a
separate test database (its name must contain `test`) created with `schema.sql`, passed in
`TEST_DATABASE_URL`, for example:

```powershell
createdb -U postgres teamsql_test
psql -U postgres -d teamsql_test -f schema.sql
$env:TEST_DATABASE_URL = "postgresql://postgres:PASSWORD@localhost:5432/teamsql_test"
```

| Owner | Command |
|---|---|
| Derya Karadeniz | `psql -d teamsql -f users_brands_niches_tests.sql` · `python db/tests/test_users_brands_niches_flask.py` |
| Şükriye Ceren Örekli | `psql -d teamsql -f db/tests/creators_campaigns_tests.sql` · `python db/tests/test_creator_campaign_flask.py` |
| Emir Selim İslam | `psql -d teamsql -f db/collaborations_payments_tests.sql` · `python db/tests/test_collaborations_payments_flask.py` · `python db/tests/payment_concurrency_test.py` (NFR-08) · `python db/tests/nfr03_sql_parameters_check.py --live` (NFR-03) |
| Erdem Hasbek | `psql -d teamsql -f db/tests/applications_invitations_tests.sql` · `psql -d teamsql -f db/crud/applications_invitations_crud.sql` · `python db/tests/test_matching_flask.py` · `python db/tests/matching_concurrency_test.py` (NFR-05) |
| Alperen Sağlam | `psql -d teamsql -f db/tests/deliverables_tests.sql` · `python db/tests/deliverables_crud_smoke.py` (seeded DB, `DATABASE_URL`) · `python db/tests/test_deliverables_flask.py` · `python db/tests/deliverables_concurrency_test.py` |
| Whole database | `python db/tests/database_guards_audit.py` (seeded DB, `DATABASE_URL`: every rule attacked with direct SQL, rolled back) · `python db/tests/guard_race_test.py` (a seeded database whose name contains `test`, in `TEST_DATABASE_URL`: two users acting at the same moment) |

The test clean-up uses `SET session_replication_role = replica` (skips the guard triggers while deleting
test rows), so the test databases need a superuser such as `postgres`.

## Ownership

| Member | Tables | Queries | Routes |
|---|---|---|---|
| Derya Karadeniz | users, brands, niches | Q-01 | routes/auth.py, brands.py, niches.py, admin.py |
| Şükriye Ceren Örekli | creators, creator_niches, campaigns | Q-02, Q-03 | routes/creator_campaigns.py |
| Erdem Hasbek | applications, invitations | Q-04 | routes/matching.py |
| Emir Selim İslam | collaborations, payments | Q-05 | routes/collaborations.py |
| Alperen Sağlam | deliverables, revision_requests, performance_metrics | Q-06, Q-07 | routes/deliverables.py |

Shared app skeleton (app.py, db.py, security.py, routes/__init__.py, routes/main.py, base templates,
style.css): set up by Emir Selim İslam.

To add your routes: create `routes/<name>.py` with a `Blueprint`, add its name to `MODULES` in
`routes/__init__.py`, and use `query_all`, `query_one`, `execute` and `transaction` from `db.py` with
`%(name)s` parameters and `login_required` / `role_required` from `security.py`. A module that is not
pushed yet is skipped, so the app always starts. To create a collaboration when an application or
invitation is accepted, call `create_from_application()` / `create_from_invitation()` from
`routes/collaborations.py` inside the accept transaction (see their docstrings).
