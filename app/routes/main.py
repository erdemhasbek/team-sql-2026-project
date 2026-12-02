"""Home page: proves the Flask -> PostgreSQL connection with raw SQL."""
from flask import Blueprint, jsonify, render_template

from ..db import get_db

bp = Blueprint("main", __name__)

# Fixed list of table names (not user input), in foreign-key order.
TABLES = ["users", "brands", "niches", "creators", "creator_niches", "campaigns",
          "applications", "invitations", "collaborations", "payments",
          "deliverables", "revision_requests", "performance_metrics"]


@bp.route("/")
def index():
    conn = get_db()
    info = conn.execute("SELECT current_database() AS database, version() AS version").fetchone()
    counts = conn.execute(
        " UNION ALL ".join(f"SELECT '{t}' AS table_name, COUNT(*) AS row_count FROM {t}" for t in TABLES)
    ).fetchall()
    return render_template("index.html", info=info, counts=counts)


@bp.route("/health")
def health():
    ok = get_db().execute("SELECT 1 AS ok").fetchone()["ok"] == 1
    return jsonify(status="ok" if ok else "error", database="connected" if ok else "unreachable")
