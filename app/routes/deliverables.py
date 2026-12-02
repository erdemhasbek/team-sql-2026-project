"""Deliverable reports (owner: Alperen Sağlam). Read-only Flask integration of Q-06 and Q-07.

The brand id comes from the URL for now. When login (FR-01) is ready it will be taken
from the session instead, and these routes will be restricted to the owning brand.
"""
from flask import Blueprint, render_template

from ..db import get_db
from db.queries import deliverables_repository as repo

bp = Blueprint("deliverables", __name__, url_prefix="/brands/<int:brand_id>")


@bp.route("/overdue-deliverables")
def overdue(brand_id):
    rows = repo.overdue_deliverables(get_db(), brand_id)
    return render_template("deliverables/overdue.html", brand_id=brand_id, rows=rows)


@bp.route("/campaigns/<int:campaign_id>/top-creators")
def top_creators(brand_id, campaign_id):
    rows = repo.above_average_engagement(get_db(), brand_id, campaign_id)
    return render_template("deliverables/top_creators.html",
                           brand_id=brand_id, campaign_id=campaign_id, rows=rows)
