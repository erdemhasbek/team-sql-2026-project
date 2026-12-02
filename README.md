# team-sql-2026-project
BBF 302E Database Systems – Creator–Brand Collaboration Platform (Flask, PostgreSQL, raw SQL)

Python + Flask, PostgreSQL 16, psycopg 3. All database access is raw, parameterized SQL (no ORM, no SQLite).

## Run it (Windows PowerShell)

```powershell
# 1. Create an empty database (or create "teamsql" in pgAdmin)
createdb -U postgres teamsql

# 2. Create the 13 tables
psql -U postgres -d teamsql -f db/schema.sql

# 3. Install the Python packages
pip install -r requirements.txt

# 4. Connection settings: copy .env.example to .env and put your password in it
copy .env.example .env

# 5. Load the sample data (about 28,000 rows; same data on every run)
python db/seed.py            # or: python db/seed.py --reset   to delete everything and reload

# 6. Start the web app, then open http://127.0.0.1:5000
python app.py
```

Both `app.py` and `db/seed.py` read `DATABASE_URL` from `.env`. Without a `.env` file, set it in
PowerShell: `$env:DATABASE_URL = "postgresql://postgres:PASSWORD@localhost:5432/teamsql"`.

Test accounts (password `Test1234!`): `admin1@teamsql.com` … `admin5@teamsql.com`,
`brand1@example.com` …, `creator1@example.com` …

## Repository layout

```
app.py                 Flask entry point (app factory, error pages)
db.py                  PostgreSQL connection per request + query helpers (psycopg 3), pagination
security.py            login state (g.user), login_required / role_required, CSRF check
routes/                one blueprint per member; routes/__init__.py lists them
templates/, static/    Jinja2 pages and CSS
db/schema.sql          CREATE TABLE statements for all 13 tables (+ trigger, indexes)
db/seed.py             sample data generator (Faker, fixed seed)
db/seed_niches.sql     the fixed niche list on its own
db/*_tests.sql         constraint tests per member
db/crud/               raw SQL CRUD operations per member
db/queries/            complex queries (Q-01 … Q-07)
```

## Ownership

| Member | Tables | Queries | Routes |
|---|---|---|---|
| Derya Karadeniz | users, brands, niches | Q-01 | routes/auth.py, brands.py, niches.py, admin.py |
| Şükriye Ceren Örekli | creators, creator_niches, campaigns | Q-02, Q-03 | |
| Erdem Hasbek | applications, invitations | Q-04 | |
| Emir Selim İslam | collaborations, payments | Q-05 | routes/collaborations.py |
| Alperen Sağlam | deliverables, revision_requests, performance_metrics | Q-06, Q-07 | |

Shared app skeleton (app.py, db.py, security.py, routes/__init__.py, routes/main.py): set up by Emir Selim İslam.

To add your routes: create `routes/<name>.py` with a `Blueprint`, add its name to `MODULES` in
`routes/__init__.py`, and use `query_all`, `query_one`, `execute` and `transaction` from `db.py` with
`%(name)s` parameters and `login_required` / `role_required` from `security.py`. A module that is not
pushed yet is skipped, so the app always starts.
