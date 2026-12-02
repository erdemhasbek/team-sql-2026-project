"""Home page with a live database check (shared by the whole team; set up by Emir Selim İslam)."""
from flask import Blueprint, jsonify, render_template

from db import query_all, query_one

bp = Blueprint("main", __name__)

# Row count of every table in one raw SQL statement (shows that Flask reaches all 13 tables)
TABLE_COUNTS_SQL = """
    SELECT 'users' AS table_name, count(*) AS row_count FROM users
    UNION ALL SELECT 'brands',              count(*) FROM brands
    UNION ALL SELECT 'niches',              count(*) FROM niches
    UNION ALL SELECT 'creators',            count(*) FROM creators
    UNION ALL SELECT 'creator_niches',      count(*) FROM creator_niches
    UNION ALL SELECT 'campaigns',           count(*) FROM campaigns
    UNION ALL SELECT 'applications',        count(*) FROM applications
    UNION ALL SELECT 'invitations',         count(*) FROM invitations
    UNION ALL SELECT 'collaborations',      count(*) FROM collaborations
    UNION ALL SELECT 'payments',            count(*) FROM payments
    UNION ALL SELECT 'deliverables',        count(*) FROM deliverables
    UNION ALL SELECT 'revision_requests',   count(*) FROM revision_requests
    UNION ALL SELECT 'performance_metrics', count(*) FROM performance_metrics"""


def database_info():
    info = query_one("SELECT current_database() AS database, version() AS version, now() AS server_time")
    info["tables"] = query_all(TABLE_COUNTS_SQL)
    return info


@bp.route("/")
def index():
    return render_template("index.html", db=database_info())


@bp.route("/api/db-check")
def db_check():
    """JSON proof that Flask is connected to PostgreSQL and runs raw SQL."""
    info = database_info()
    return jsonify(status="connected", database=info["database"], version=info["version"],
                   server_time=info["server_time"].isoformat(),
                   tables={r["table_name"]: r["row_count"] for r in info["tables"]})

