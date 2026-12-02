"""PostgreSQL connectivity with psycopg 3 (raw SQL, no ORM).

One connection per request, stored in flask.g. Rows come back as dicts so templates
can use column names. The request's transaction is committed when the request ends
without an error and rolled back otherwise, so a failed operation never leaves
half-written data behind.
"""
import psycopg
from flask import current_app, g
from psycopg.rows import dict_row


def get_db():
    if "db" not in g:
        g.db = psycopg.connect(current_app.config["DATABASE_URL"], row_factory=dict_row)
    return g.db


def close_db(exc=None):
    conn = g.pop("db", None)
    if conn is None:
        return
    if exc is None:
        conn.commit()
    else:
        conn.rollback()
    conn.close()


def init_app(app):
    app.teardown_appcontext(close_db)
