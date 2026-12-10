"""Database access for the TeamSQL Flask app (shared by the whole team; set up by Emir Selim İslam): PostgreSQL through psycopg 3, raw SQL only (no ORM).

One connection per request is opened on first use, kept in flask.g and closed when the request ends.
The connection runs in autocommit mode: every single statement is its own transaction. When several
statements must succeed or fail together (e.g. accepting an application, FR-07 / NFR-05), wrap them:

    with transaction():
        execute("UPDATE applications SET status = 'accepted' ... WHERE application_id = %(id)s", {...})
        query_one("INSERT INTO collaborations (...) VALUES (...) RETURNING collaboration_id", {...})

If any statement inside the block raises an error, everything in the block is rolled back.

All values are passed as parameters (%(name)s placeholders); SQL text is never built from user input,
which prevents SQL injection (NFR-03).
"""
from __future__ import annotations

import psycopg
from flask import current_app, g, request
from psycopg.rows import dict_row

PAGE_SIZE = 20                                     # NFR-06: lists show 20 rows per page
MAX_PAGE = 100_000                                 # keeps OFFSET far inside PostgreSQL's BIGINT range


def page_number() -> int:
    """The ?page= number of the current request (1 if missing or invalid, at most MAX_PAGE)."""
    try:
        return min(MAX_PAGE, max(1, int(request.args.get("page", 1))))
    except (TypeError, ValueError):
        return 1


def get_db() -> psycopg.Connection:
    """Return this request's connection, opening it on first use.

    The session time zone is set when the connection opens (APP_TIMEZONE, default Europe/Istanbul),
    so CURRENT_DATE, now()::date and TIMESTAMPTZ values shown to users follow Turkish time
    even when the database server runs in UTC.
    """
    if "db" not in g:
        g.db = psycopg.connect(current_app.config["DATABASE_URL"], autocommit=True, row_factory=dict_row,
                               options=f"-c TimeZone={current_app.config['APP_TIMEZONE']}")
    return g.db


def close_db(exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_app(app):
    app.teardown_appcontext(close_db)


def query_all(sql: str, params=None) -> list[dict]:
    """Run a SELECT and return all rows as dictionaries."""
    with get_db().cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def query_one(sql: str, params=None) -> dict | None:
    """Run a SELECT (or INSERT/UPDATE/DELETE ... RETURNING) and return the first row or None."""
    with get_db().cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()


def execute(sql: str, params=None) -> int:
    """Run an INSERT/UPDATE/DELETE without RETURNING and return the number of affected rows."""
    with get_db().cursor() as cur:
        cur.execute(sql, params)
        return cur.rowcount


def transaction():
    """Context manager: all statements inside run as one transaction (commit or rollback)."""
    return get_db().transaction()
