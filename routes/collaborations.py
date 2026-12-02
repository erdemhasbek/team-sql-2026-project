"""Collaborations and payments (FR-10, FR-13) and the campaign financial report Q-05 (FR-15).
Owner: Emir Selim İslam.

Who may do what (NFR-02):
  * see a collaboration and its payments: the brand that owns the campaign, the creator, an admin
  * record a payment, mark it paid / failed, complete the collaboration: the brand
  * cancel the collaboration: the brand or the creator
  * delete a payment that is not paid: an admin (paid payments are protected by a trigger)

Collaborations are created when an application or invitation is accepted. That happens in
Erdem's accept routes; they call create_from_application() / create_from_invitation() below
inside their own transaction.
"""
from decimal import Decimal, InvalidOperation

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for
from psycopg import errors

from db import PAGE_SIZE, execute, page_number, query_all, query_one, transaction
from security import login_required, role_required

bp = Blueprint("collaborations", __name__)

STATUSES = ("active", "completed", "cancelled")


class Refused(Exception):
    """Raised inside a transaction: everything in it is rolled back and the message is shown."""


# Collaboration with campaign, brand, creator and payment totals. The derived table "p" sums the
# payments per collaboration first, so every collaboration stays one row (no double counting).
# The SQL text is a constant; values are always %(name)s parameters.
COLLABORATION_SELECT = """
    SELECT co.collaboration_id, co.campaign_id, co.creator_id, co.application_id, co.invitation_id,
           co.agreed_fee, co.status, co.created_at, co.ended_at,
           ca.title AS campaign, ca.brand_id, b.company_name AS brand, cr.display_name AS creator,
           COALESCE(p.paid, 0) AS paid, COALESCE(p.pending, 0) AS pending
    FROM collaborations co
    JOIN campaigns ca ON ca.campaign_id = co.campaign_id
    JOIN brands b     ON b.brand_id = ca.brand_id
    JOIN creators cr  ON cr.creator_id = co.creator_id
    LEFT JOIN (SELECT collaboration_id,
                      SUM(amount) FILTER (WHERE status = 'paid')    AS paid,
                      SUM(amount) FILTER (WHERE status = 'pending') AS pending
               FROM payments
               GROUP BY collaboration_id) p ON p.collaboration_id = co.collaboration_id
"""


def user_params(**extra):
    return {"role": g.user["role"], "uid": g.user["user_id"], **extra}


def can_see(row) -> bool:
    role, uid = g.user["role"], g.user["user_id"]
    return role == "admin" or (role == "brand" and row["brand_id"] == uid) or \
        (role == "creator" and row["creator_id"] == uid)


def get_visible_collaboration(collaboration_id):
    row = query_one(COLLABORATION_SELECT + " WHERE co.collaboration_id = %(id)s", {"id": collaboration_id})
    if row is None:
        abort(404)
    if not can_see(row):
        abort(403)
    return row


def back_to(collaboration_id):
    return redirect(url_for("collaborations.show_collaboration", collaboration_id=collaboration_id))


# ── for Erdem's accept routes (call inside "with transaction():") ───────────────────────────

def create_from_application(application_id):
    """Insert the collaboration of an application that was just set to 'accepted' (FR-07)."""
    return query_one(
        """INSERT INTO collaborations (campaign_id, creator_id, application_id, agreed_fee)
           SELECT campaign_id, creator_id, application_id, proposed_fee
           FROM applications
           WHERE application_id = %(id)s AND status = 'accepted'
           RETURNING collaboration_id""", {"id": application_id})


def create_from_invitation(invitation_id):
    """Insert the collaboration of an invitation that was just set to 'accepted' (FR-09)."""
    return query_one(
        """INSERT INTO collaborations (campaign_id, creator_id, invitation_id, agreed_fee)
           SELECT campaign_id, creator_id, invitation_id, offered_fee
           FROM invitations
           WHERE invitation_id = %(id)s AND status = 'accepted'
           RETURNING collaboration_id""", {"id": invitation_id})


# ── collaborations ─────────────────────────────────────────────────────────────────────────

@bp.route("/collaborations")
@login_required
def list_collaborations():
    """FR-10: the brand sees the collaborations of its campaigns, the creator its own, an admin all."""
    status = request.args.get("status") if request.args.get("status") in STATUSES else None
    page = page_number()
    rows = query_all(
        COLLABORATION_SELECT + """
        WHERE (%(role)s = 'admin'
               OR (%(role)s = 'brand'   AND ca.brand_id = %(uid)s)
               OR (%(role)s = 'creator' AND co.creator_id = %(uid)s))
          AND (%(status)s::text IS NULL OR co.status = %(status)s)
        ORDER BY co.created_at DESC, co.collaboration_id DESC
        LIMIT %(limit)s OFFSET %(offset)s""",
        user_params(status=status, limit=PAGE_SIZE + 1, offset=(page - 1) * PAGE_SIZE))
    return render_template("collaborations/list.html", rows=rows[:PAGE_SIZE], has_next=len(rows) > PAGE_SIZE,
                           page=page, status=status, statuses=STATUSES)


@bp.route("/collaborations/<int:collaboration_id>")
@login_required
def show_collaboration(collaboration_id):
    co = get_visible_collaboration(collaboration_id)
    payments = query_all(
        """SELECT payment_id, amount, status, note, recorded_at, paid_at
           FROM payments WHERE collaboration_id = %(id)s
           ORDER BY recorded_at, payment_id""", {"id": collaboration_id})
    deliverables = query_one(
        """SELECT count(*) AS total, count(*) FILTER (WHERE status = 'approved') AS approved
           FROM deliverables WHERE collaboration_id = %(id)s""", {"id": collaboration_id})
    available = co["agreed_fee"] - co["paid"] - co["pending"]
    is_brand = g.user["role"] == "brand" and g.user["user_id"] == co["brand_id"]
    is_creator = g.user["role"] == "creator" and g.user["user_id"] == co["creator_id"]
    return render_template("collaborations/detail.html", co=co, payments=payments, deliverables=deliverables,
                           available=available, is_brand=is_brand, is_creator=is_creator)


@bp.route("/collaborations/<int:collaboration_id>/complete", methods=["POST"])
@role_required("brand")
def complete(collaboration_id):
    """FR-10: guarded update. Only an active collaboration of this brand with at least one
    deliverable, all of them approved, becomes 'completed'."""
    row = query_one(
        """UPDATE collaborations co
           SET status = 'completed', ended_at = now()
           WHERE co.collaboration_id = %(id)s
             AND co.status = 'active'
             AND EXISTS (SELECT 1 FROM campaigns ca
                         WHERE ca.campaign_id = co.campaign_id AND ca.brand_id = %(uid)s)
             AND EXISTS     (SELECT 1 FROM deliverables d WHERE d.collaboration_id = co.collaboration_id)
             AND NOT EXISTS (SELECT 1 FROM deliverables d WHERE d.collaboration_id = co.collaboration_id
                                                            AND d.status <> 'approved')
           RETURNING co.collaboration_id""", user_params(id=collaboration_id))
    if row:
        flash("The collaboration is completed.", "success")
    else:
        flash("Not completed: the collaboration must be active, belong to your campaign and have at least "
              "one deliverable, all of them approved.", "error")
    return back_to(collaboration_id)


@bp.route("/collaborations/<int:collaboration_id>/cancel", methods=["POST"])
@role_required("brand", "creator")
def cancel(collaboration_id):
    """FR-10: cancel while no deliverable is approved; pending payments become 'failed'
    in the same transaction (design assumption from Milestone 2)."""
    try:
        with transaction():
            row = query_one(
                """UPDATE collaborations co
                   SET status = 'cancelled', ended_at = now()
                   WHERE co.collaboration_id = %(id)s
                     AND co.status = 'active'
                     AND (co.creator_id = %(uid)s
                          OR EXISTS (SELECT 1 FROM campaigns ca
                                     WHERE ca.campaign_id = co.campaign_id AND ca.brand_id = %(uid)s))
                     AND NOT EXISTS (SELECT 1 FROM deliverables d
                                     WHERE d.collaboration_id = co.collaboration_id AND d.status = 'approved')
                   RETURNING co.collaboration_id""", user_params(id=collaboration_id))
            if row is None:
                raise Refused("Not cancelled: only an active collaboration of yours without approved "
                              "deliverables can be cancelled.")
            failed = execute(
                "UPDATE payments SET status = 'failed' WHERE collaboration_id = %(id)s AND status = 'pending'",
                {"id": collaboration_id})
    except Refused as refusal:
        flash(str(refusal), "error")
    else:
        flash(f"The collaboration is cancelled. {failed} pending payment(s) marked as failed.", "success")
    return back_to(collaboration_id)


# ── payments ───────────────────────────────────────────────────────────────────────────────

def parse_amount(text):
    try:
        amount = Decimal((text or "").strip().replace(",", "."))
    except InvalidOperation:
        return None
    if amount <= 0 or amount != amount.quantize(Decimal("0.01")) or amount >= Decimal("10000000000"):
        return None
    return amount


@bp.route("/collaborations/<int:collaboration_id>/payments", methods=["POST"])
@role_required("brand")
def record_payment(collaboration_id):
    """FR-13, NFR-08: record a payment only if paid + pending + amount <= agreed fee.
    The collaboration row is locked (FOR UPDATE) for the whole transaction, so two requests for
    the same collaboration run one after the other and can never both pass the check."""
    amount = parse_amount(request.form.get("amount"))
    note = (request.form.get("note") or "").strip()[:500] or None
    if amount is None:
        flash("Enter a positive amount with at most two decimals.", "error")
        return back_to(collaboration_id)
    try:
        with transaction():
            co = query_one(
                """SELECT co.agreed_fee, co.status
                   FROM collaborations co
                   JOIN campaigns ca ON ca.campaign_id = co.campaign_id
                   WHERE co.collaboration_id = %(id)s AND ca.brand_id = %(uid)s
                   FOR UPDATE OF co""", user_params(id=collaboration_id))
            if co is None:
                raise Refused("Only the brand of this collaboration can record payments.")
            if co["status"] == "cancelled":
                raise Refused("No payments can be recorded for a cancelled collaboration.")
            used = query_one(
                """SELECT COALESCE(SUM(amount), 0) AS used
                   FROM payments
                   WHERE collaboration_id = %(id)s AND status IN ('paid', 'pending')""",
                {"id": collaboration_id})["used"]
            if used + amount > co["agreed_fee"]:
                raise Refused(f"Refused: paid + pending would be {used + amount:,.2f}, more than the agreed fee "
                              f"{co['agreed_fee']:,.2f}. At most {co['agreed_fee'] - used:,.2f} can still be recorded.")
            query_one(
                """INSERT INTO payments (collaboration_id, amount, note)
                   VALUES (%(id)s, %(amount)s, %(note)s)
                   RETURNING payment_id""", {"id": collaboration_id, "amount": amount, "note": note})
    except Refused as refusal:
        flash(str(refusal), "error")
    else:
        flash(f"Payment of {amount:,.2f} recorded as pending.", "success")
    return back_to(collaboration_id)


# Guarded updates pending -> paid / failed (FR-13). Only the brand of the collaboration may do it,
# and only while the payment is still pending and the collaboration is not cancelled.
MARK_PAID_SQL = """
    UPDATE payments p
    SET status = 'paid', paid_at = now()
    WHERE p.payment_id = %(pid)s
      AND p.status = 'pending'
      AND EXISTS (SELECT 1 FROM collaborations co
                  JOIN campaigns ca ON ca.campaign_id = co.campaign_id
                  WHERE co.collaboration_id = p.collaboration_id
                    AND co.status <> 'cancelled' AND ca.brand_id = %(uid)s)
    RETURNING p.amount"""

MARK_FAILED_SQL = """
    UPDATE payments p
    SET status = 'failed'
    WHERE p.payment_id = %(pid)s
      AND p.status = 'pending'
      AND EXISTS (SELECT 1 FROM collaborations co
                  JOIN campaigns ca ON ca.campaign_id = co.campaign_id
                  WHERE co.collaboration_id = p.collaboration_id
                    AND co.status <> 'cancelled' AND ca.brand_id = %(uid)s)
    RETURNING p.amount"""


def set_payment_status(payment_id, sql, new_status):
    target = query_one("SELECT collaboration_id FROM payments WHERE payment_id = %(pid)s", {"pid": payment_id})
    if target is None:
        abort(404)
    row = query_one(sql, {"pid": payment_id, "uid": g.user["user_id"]})
    if row:
        flash(f"Payment of {row['amount']:,.2f} marked as {new_status}.", "success")
    else:
        flash("Nothing changed: only a pending payment of your own collaboration can be changed.", "error")
    return back_to(target["collaboration_id"])


@bp.route("/payments/<int:payment_id>/paid", methods=["POST"])
@role_required("brand")
def mark_paid(payment_id):
    return set_payment_status(payment_id, MARK_PAID_SQL, "paid")


@bp.route("/payments/<int:payment_id>/failed", methods=["POST"])
@role_required("brand")
def mark_failed(payment_id):
    return set_payment_status(payment_id, MARK_FAILED_SQL, "failed")


@bp.route("/payments/<int:payment_id>/delete", methods=["POST"])
@role_required("admin")
def delete_payment(payment_id):
    """Admin deletes a pending or failed payment. A paid payment is a financial record: the trigger
    trg_protect_final_payments raises an exception and the row stays."""
    target = query_one("SELECT collaboration_id FROM payments WHERE payment_id = %(pid)s", {"pid": payment_id})
    if target is None:
        abort(404)
    try:
        execute("DELETE FROM payments WHERE payment_id = %(pid)s", {"pid": payment_id})
    except errors.RaiseException as err:                 # SQLSTATE P0001, raised by the trigger
        flash(f"Not deleted: {err.diag.message_primary}. Paid payments are kept as financial records.", "error")
    else:
        flash("The payment was deleted.", "success")
    return back_to(target["collaboration_id"])


# ── Q-05: campaign financial report (FR-15) ─────────────────────────────────────────────────

Q05_SQL = """
    WITH pay AS (
        SELECT collaboration_id,
               SUM(amount) FILTER (WHERE status = 'paid')    AS paid,
               SUM(amount) FILTER (WHERE status = 'pending') AS pending
        FROM payments
        GROUP BY collaboration_id
    )
    SELECT ca.campaign_id, ca.title, ca.status, ca.budget,
           COUNT(co.collaboration_id) FILTER (WHERE co.status <> 'cancelled')          AS collaborations,
           COUNT(co.collaboration_id) FILTER (WHERE co.status = 'cancelled')           AS cancelled,
           COALESCE(SUM(co.agreed_fee) FILTER (WHERE co.status <> 'cancelled'), 0)     AS committed,
           COALESCE(SUM(p.paid), 0)                                                    AS paid,
           COALESCE(SUM(p.pending), 0)                                                 AS pending,
           COALESCE(SUM(co.agreed_fee - COALESCE(p.paid, 0))
                    FILTER (WHERE co.status <> 'cancelled'), 0)                        AS outstanding,
           ca.budget - COALESCE(SUM(co.agreed_fee) FILTER (WHERE co.status <> 'cancelled'), 0)
                                                                                       AS uncommitted_budget
    FROM campaigns ca
    LEFT JOIN collaborations co ON co.campaign_id = ca.campaign_id
    LEFT JOIN pay p             ON p.collaboration_id = co.collaboration_id
    WHERE ca.brand_id = %(brand_id)s
    GROUP BY ca.campaign_id
    ORDER BY outstanding DESC, ca.campaign_id"""

REPORT_COLUMNS = ("budget", "collaborations", "cancelled", "committed", "paid", "pending", "outstanding",
                  "uncommitted_budget")


@bp.route("/reports/finance")
@role_required("brand", "admin")
def finance_report():
    """Q-05: a brand sees its own campaigns; an admin chooses the brand (?brand_id=)."""
    brands = []
    if g.user["role"] == "brand":
        brand_id = g.user["user_id"]
    else:
        brands = query_all("""SELECT b.brand_id, b.company_name, u.email
                              FROM brands b JOIN users u ON u.user_id = b.brand_id
                              ORDER BY b.company_name""")
        try:
            brand_id = int(request.args.get("brand_id", ""))
        except ValueError:
            brand_id = brands[0]["brand_id"] if brands else 0
    brand = query_one("SELECT brand_id, company_name FROM brands WHERE brand_id = %(id)s", {"id": brand_id})
    rows = query_all(Q05_SQL, {"brand_id": brand_id}) if brand else []
    totals = {k: sum(r[k] for r in rows) for k in REPORT_COLUMNS}
    return render_template("collaborations/finance.html", rows=rows, totals=totals, brand=brand, brands=brands)
