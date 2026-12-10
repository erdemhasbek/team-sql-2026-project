from flask import Blueprint, render_template

from db import query_all

bp = Blueprint("niches", __name__)


@bp.route("/niches")
def list_niches():
    rows = query_all(
        """
        SELECT
            n.niche_id,
            n.name,
            COUNT(DISTINCT cn.creator_id) FILTER (WHERE u_c.status = 'active') AS active_creators,
            COUNT(DISTINCT c.campaign_id) FILTER (WHERE c.status = 'open' AND u_b.status = 'active') AS open_campaigns
        FROM niches n
        LEFT JOIN creator_niches cn ON cn.niche_id = n.niche_id
        LEFT JOIN users u_c ON u_c.user_id = cn.creator_id
        LEFT JOIN campaigns c ON c.niche_id = n.niche_id
        LEFT JOIN users u_b ON u_b.user_id = c.brand_id
        GROUP BY n.niche_id, n.name
        ORDER BY n.name
        """
    )
    return render_template("niches/list.html", rows=rows)