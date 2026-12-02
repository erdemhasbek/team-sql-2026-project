# team-sql-2026-project
BBF 302E Database Systems – Creator–Brand Collaboration Platform (Flask, PostgreSQL, raw SQL)

## Running the application

Requirements: Python 3.9+, PostgreSQL (14+). SQLite and ORMs are not used; every query is raw SQL through psycopg 3.

```sh
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
createdb teamsql
psql -d teamsql -f schema.sql                      # 13 tables, keys, constraints, trigger
export DATABASE_URL=postgresql://postgres:PASSWORD@localhost:5432/teamsql   # or copy .env.example to .env
python seed.py                                     # sample data for all 13 tables
python run.py                                      # http://127.0.0.1:5000
```

| Route | What it runs |
|---|---|
| `/` | Connection check and row count of every table (raw SQL) |
| `/health` | `SELECT 1`, returns JSON |
| `/brands/<brand_id>/overdue-deliverables` | Q-07 overdue deliverables with revision rounds |
| `/brands/<brand_id>/campaigns/<campaign_id>/top-creators` | Q-06 creators above the campaign's average engagement |

## Project structure

```
app/            Flask application (factory in __init__.py, db.py = psycopg connection per request)
app/routes/     Blueprints
app/templates/  Jinja templates
db/queries/     Raw SQL repository modules and .sql files of the complex queries
db/tests/       Constraint tests (psql) and CRUD smoke tests (Python)
schema.sql      Creates the database (Milestone 2 design)
seed.py         Loads reproducible sample data
```
