from decimal import Decimal

from flask import Blueprint, flash, g, redirect, render_template, request, url_for
from psycopg.errors import ForeignKeyViolation

from db import PAGE_SIZE, execute, page_number, query_all, query_one
from security import role_required

bp = Blueprint("admin", __name__)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@bp.route("/admin/users")
@role_required("admin")
def users():
    page = min(page_number(), 10_000)
    offset = (page - 1) * PAGE_SIZE

    role = (request.args.get("role") or "").strip().lower()
    if role not in ("admin", "brand", "creator"):
        role = ""

    status = (request.args.get("status") or "").strip().lower()
    if status not in ("active", "suspended"):
        status = ""

    q = (request.args.get("q") or "").strip().lower()
    pattern = f"%{_escape_like(q)}%" if q else ""

    total_row = query_one(
        """
        SELECT COUNT(*) AS cnt
        FROM users
        WHERE (%(role)s = '' OR role = %(role)s)
          AND (%(status)s = '' OR status = %(status)s)
          AND (%(q)s = '' OR email ILIKE %(pattern)s ESCAPE '\\')
        """,
        {"role": role, "status": status, "q": q, "pattern": pattern},
    )

    rows = query_all(
        """
        SELECT user_id, email, role, status, created_at,
               EXISTS (SELECT 1 FROM brands b WHERE b.brand_id = users.user_id)
                 OR EXISTS (SELECT 1 FROM creators c WHERE c.creator_id = users.user_id) AS has_profile
        FROM users
        WHERE (%(role)s = '' OR role = %(role)s)
          AND (%(status)s = '' OR status = %(status)s)
          AND (%(q)s = '' OR email ILIKE %(pattern)s ESCAPE '\\')
        ORDER BY user_id ASC
        LIMIT %(limit)s OFFSET %(offset)s
        """,
        {
            "role": role,
            "status": status,
            "q": q,
            "pattern": pattern,
            "limit": PAGE_SIZE,
            "offset": offset,
        },
    )

    total = total_row["cnt"] if total_row else 0
    has_next = offset + len(rows) < total

    return render_template(
        "admin/users.html",
        rows=rows,
        role=role,
        status=status,
        q=q,
        page=page,
        has_next=has_next,
        total=total,
    )


@bp.route("/admin/users/<int:user_id>/status", methods=["POST"])
@role_required("admin")
def toggle_user_status(user_id: int):
    target = query_one(
        "SELECT user_id, email, role, status FROM users WHERE user_id = %(id)s",
        {"id": user_id},
    )
    if target is None:
        flash("User not found.", "error")
        return redirect(url_for("admin.users"))

    if target["user_id"] == g.user["user_id"]:
        flash("You cannot suspend your own administrator account.", "error")
        return redirect(url_for("admin.users"))

    if target["status"] == "active":
        if target["role"] == "admin":
            active_admins = query_one(
                "SELECT COUNT(*) AS cnt FROM users WHERE role = 'admin' AND status = 'active'"
            )
            if active_admins and active_admins["cnt"] <= 1:
                flash("Cannot suspend the last active administrator.", "error")
                return redirect(url_for("admin.users"))

        updated = execute(
            """
            UPDATE users
            SET status = 'suspended'
            WHERE user_id = %(id)s AND status = 'active'
            """,
            {"id": user_id},
        )
        if updated:
            flash(f"Suspended {target['email']}.", "success")
    else:
        updated = execute(
            """
            UPDATE users
            SET status = 'active'
            WHERE user_id = %(id)s AND status = 'suspended'
            """,
            {"id": user_id},
        )
        if updated:
            flash(f"Reactivated {target['email']}.", "success")

    return redirect(url_for("admin.users"))


@bp.route("/admin/users/<int:user_id>/delete", methods=["POST"])
@role_required("admin")
def delete_user(user_id: int):
    target = query_one(
        "SELECT user_id, email, role FROM users WHERE user_id = %(id)s",
        {"id": user_id},
    )
    if target is None:
        flash("User not found.", "error")
        return redirect(url_for("admin.users"))

    if target["user_id"] == g.user["user_id"] or target["role"] == "admin":
        flash("Administrator accounts cannot be deleted.", "error")
        return redirect(url_for("admin.users"))

    try:
        execute("DELETE FROM users WHERE user_id = %(id)s", {"id": user_id})
        flash(f"Deleted user {target['email']}.", "success")
    except ForeignKeyViolation:
        flash(
            "Cannot delete this account because dependent business records "
            "(campaigns, applications, invitations, or collaborations) still exist. "
            "Suspend the account instead.",
            "error",
        )

    return redirect(url_for("admin.users"))


@bp.route("/admin/report")
@role_required("admin")
def report():
    user_summary = query_all(
        """
        SELECT
            role,
            COUNT(*) AS total_users,
            COUNT(*) FILTER (WHERE status = 'active') AS active_users,
            COUNT(*) FILTER (WHERE status = 'suspended') AS suspended_users
        FROM users
        GROUP BY role
        ORDER BY role
        """
    )

    campaign_summary = query_one(
        """
        SELECT
            COUNT(*) AS total_campaigns,
            COUNT(*) FILTER (WHERE status = 'open') AS open_campaigns,
            COUNT(*) FILTER (WHERE status = 'closed') AS closed_campaigns
        FROM campaigns
        """
    )

    industry_rows = query_all(
        """
        SELECT
            b.industry,
            COUNT(DISTINCT b.brand_id) AS brand_count,
            COUNT(DISTINCT c.campaign_id) FILTER (WHERE c.status = 'open') AS open_campaigns,
            COUNT(DISTINCT co.collaboration_id) FILTER (WHERE co.status <> 'cancelled') AS collaborations,
            COALESCE(SUM(co.agreed_fee) FILTER (WHERE co.status <> 'cancelled'), 0)::NUMERIC(12, 2) AS committed_fees,
            COALESCE(SUM(p.paid_amount) FILTER (WHERE co.status <> 'cancelled'), 0)::NUMERIC(12, 2) AS paid_total
        FROM brands b
        LEFT JOIN campaigns c ON c.brand_id = b.brand_id
        LEFT JOIN collaborations co ON co.campaign_id = c.campaign_id
        LEFT JOIN (
            SELECT
                collaboration_id,
                COALESCE(SUM(amount) FILTER (WHERE status = 'paid'), 0) AS paid_amount
            FROM payments
            GROUP BY collaboration_id
        ) p ON p.collaboration_id = co.collaboration_id
        GROUP BY b.industry
        HAVING COUNT(DISTINCT c.campaign_id) > 0
        ORDER BY committed_fees DESC, brand_count DESC, b.industry ASC
        """
    )

    totals = {
        "brand_count": sum(r["brand_count"] for r in industry_rows),
        "open_campaigns": sum(r["open_campaigns"] for r in industry_rows),
        "collaborations": sum(r["collaborations"] for r in industry_rows),
        "committed_fees": sum((r["committed_fees"] for r in industry_rows), Decimal("0.00")),
        "paid_total": sum((r["paid_total"] for r in industry_rows), Decimal("0.00")),
    }

    return render_template(
        "admin/report.html",
        user_summary=user_summary,
        campaign_summary=campaign_summary,
        industry_rows=industry_rows,
        totals=totals,
    )