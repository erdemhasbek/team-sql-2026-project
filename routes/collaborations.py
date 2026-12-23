"""Collaborations, payments and the campaign report.
Owner: Emir Selim İslam · FR-10, FR-13, FR-15 · NFR-03, NFR-08 · Q-05.

Who may do what (NFR-02):
  * see a collaboration and its payments: the brand that owns the campaign, the creator, an admin
  * record a payment, mark it paid / failed, complete the collaboration: the brand (403 for others)
  * cancel the collaboration: the brand or the creator
  * delete a payment that is not paid: an admin (paid payments are protected by a trigger)
  * payment history (FR-13): a creator sees its own earnings, a brand the payments it recorded

Every SQL statement below is a constant string; all values are bound %(name)s parameters (NFR-03).

Collaborations are created when an application or an invitation is accepted. That happens in the
matching routes (Erdem Hasbek, FR-07 / FR-09); they call create_from_application() /
create_from_invitation() below inside their own transaction (NFR-05).
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for
from psycopg import errors

from db import PAGE_SIZE, execute, page_number, query_all, query_one, transaction
from security import login_required, role_required

bp = Blueprint("collaborations", __name__)

STATUSES = ("active", "completed", "cancelled")
PAYMENT_STATUSES = ("pending", "paid", "failed")
MAX_AMOUNT = Decimal("9999999999.99")             # NUMERIC(12,2)
MAX_SQL_INTEGER = 2_147_483_647


class Refused(Exception):
    """Raised inside a transaction: everything in it is rolled back and the message is shown."""


class CapExceeded(Refused):
    """paid + pending + the new amount would be more than the agreed fee (FR-13, NFR-08)."""


class CollaborationExists(Refused):
    """The campaign–creator pair already has a collaboration (UNIQUE (campaign_id, creator_id))."""


def parse_int(value, minimum=1):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if minimum <= number <= MAX_SQL_INTEGER else None


def parse_amount(value):
    """A positive amount with at most two decimals ("1500", "1500.50" or "1500,50"), else None."""
    try:
        amount = Decimal((value or "").strip().replace(",", "."))
    except InvalidOperation:
        return None
    if not amount.is_finite() or amount <= 0 or amount > MAX_AMOUNT or amount != amount.quantize(Decimal("0.01")):
        return None
    return amount


def owner_of_collaboration(collaboration_id):
    """brand_id, creator_id and status of a collaboration, or None if it does not exist."""
    return query_one(
        """SELECT co.collaboration_id, co.creator_id, co.status, ca.brand_id
           FROM collaborations co
           JOIN campaigns ca ON ca.campaign_id = co.campaign_id
           WHERE co.collaboration_id = %(id)s""",
        {"id": collaboration_id})


def back_to(collaboration_id):
    return redirect(url_for("collaborations.show_collaboration", collaboration_id=collaboration_id))


# ── for the matching routes (call inside "with transaction():") ──────────────────────────────

def create_from_application(application_id):
    """Insert the collaboration of an application that was just set to 'accepted' (FR-07).

    Use it inside the accept transaction, after the guarded UPDATE of the application:

        with transaction():
            if query_one("UPDATE applications SET status = 'accepted', resolved_at = now() "
                         "WHERE application_id = %(id)s AND status = 'pending' ... RETURNING ...", p) is None:
                raise Refused("...")
            create_from_application(application_id)       # this function
            execute("UPDATE invitations SET status = 'cancelled' ... WHERE ... AND status = 'pending'", p)

    Returns {"collaboration_id": ...}, or None if the application is not 'accepted'.
    Raises CollaborationExists if the pair already has a collaboration (e.g. the creator accepted an
    invitation at the same moment); the exception rolls the whole accept transaction back.
    """
    try:
        return query_one(
            """INSERT INTO collaborations (campaign_id, creator_id, application_id, agreed_fee)
               SELECT campaign_id, creator_id, application_id, proposed_fee
               FROM applications
               WHERE application_id = %(id)s AND status = 'accepted'
               RETURNING collaboration_id""", {"id": application_id})
    except errors.UniqueViolation as err:
        raise CollaborationExists("This creator already has a collaboration in this campaign.") from err


def create_from_invitation(invitation_id):
    """Insert the collaboration of an invitation that was just set to 'accepted' (FR-09).
    Same contract as create_from_application()."""
    try:
        return query_one(
            """INSERT INTO collaborations (campaign_id, creator_id, invitation_id, agreed_fee)
               SELECT campaign_id, creator_id, invitation_id, offered_fee
               FROM invitations
               WHERE invitation_id = %(id)s AND status = 'accepted'
               RETURNING collaboration_id""", {"id": invitation_id})
    except errors.UniqueViolation as err:
        raise CollaborationExists("This creator already has a collaboration in this campaign.") from err


# ── collaborations (FR-10) ──────────────────────────────────────────────────────────────────

@bp.route("/collaborations")
@login_required
def list_collaborations():
    """The brand sees the collaborations of its campaigns, the creator its own, an admin all."""
    status = request.args.get("status") or None
    campaign_id = parse_int(request.args.get("campaign_id"))
    invalid_filter = False
    if status is not None and status not in STATUSES:
        flash("Choose a valid status.", "error")
        invalid_filter = True
    if request.args.get("campaign_id") and campaign_id is None:
        flash("Campaign filter must be a valid id.", "error")
        invalid_filter = True
    page = page_number()
    rows = [] if invalid_filter else query_all(
        """SELECT co.collaboration_id, co.status, co.agreed_fee, co.created_at,
                  ca.campaign_id, ca.title AS campaign, b.company_name AS brand, cr.display_name AS creator,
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
           WHERE (%(role)s = 'admin'
                  OR (%(role)s = 'brand'   AND ca.brand_id = %(uid)s)
                  OR (%(role)s = 'creator' AND co.creator_id = %(uid)s))
             AND (%(status)s::text IS NULL OR co.status = %(status)s)
             AND (%(campaign_id)s::integer IS NULL OR co.campaign_id = %(campaign_id)s)
           ORDER BY co.created_at DESC, co.collaboration_id DESC
           LIMIT %(limit)s OFFSET %(offset)s""",
        {"role": g.user["role"], "uid": g.user["user_id"], "status": status, "campaign_id": campaign_id,
         "limit": PAGE_SIZE + 1, "offset": (page - 1) * PAGE_SIZE})
    return render_template("collaborations/list.html", rows=rows[:PAGE_SIZE], has_next=len(rows) > PAGE_SIZE,
                           page=page, statuses=STATUSES,
                           filters={"status": request.args.get("status", ""),
                                    "campaign_id": request.args.get("campaign_id", "")})


def render_detail(collaboration_id, form=None, form_errors=None):
    co = query_one(
        """SELECT co.collaboration_id, co.campaign_id, co.creator_id, co.application_id, co.invitation_id,
                  co.agreed_fee, co.status, co.created_at, co.ended_at,
                  ca.title AS campaign, ca.brand_id, b.company_name AS brand, cr.display_name AS creator,
                  bu.status AS brand_status, cu.status AS creator_status,
                  COALESCE(p.paid, 0) AS paid, COALESCE(p.pending, 0) AS pending
           FROM collaborations co
           JOIN campaigns ca ON ca.campaign_id = co.campaign_id
           JOIN brands b     ON b.brand_id = ca.brand_id
           JOIN creators cr  ON cr.creator_id = co.creator_id
           JOIN users bu     ON bu.user_id = ca.brand_id
           JOIN users cu     ON cu.user_id = co.creator_id
           LEFT JOIN (SELECT collaboration_id,
                             SUM(amount) FILTER (WHERE status = 'paid')    AS paid,
                             SUM(amount) FILTER (WHERE status = 'pending') AS pending
                      FROM payments
                      WHERE collaboration_id = %(id)s
                      GROUP BY collaboration_id) p ON p.collaboration_id = co.collaboration_id
           WHERE co.collaboration_id = %(id)s""",
        {"id": collaboration_id})
    if co is None:
        abort(404)
    role, uid = g.user["role"], g.user["user_id"]
    is_brand = role == "brand" and co["brand_id"] == uid
    is_creator = role == "creator" and co["creator_id"] == uid
    if not (is_brand or is_creator or role == "admin"):
        abort(403)
    payments = query_all(
        """SELECT payment_id, amount, status, note, recorded_at, paid_at
           FROM payments
           WHERE collaboration_id = %(id)s
           ORDER BY recorded_at, payment_id""",
        {"id": collaboration_id})
    deliverables = query_one(
        """SELECT count(*) AS total, count(*) FILTER (WHERE status = 'approved') AS approved
           FROM deliverables
           WHERE collaboration_id = %(id)s""",
        {"id": collaboration_id})
    return render_template("collaborations/detail.html", co=co, payments=payments, deliverables=deliverables,
                           available=co["agreed_fee"] - co["paid"] - co["pending"],
                           is_brand=is_brand, is_creator=is_creator,
                           form=form or {}, form_errors=form_errors or {})


@bp.route("/collaborations/<int:collaboration_id>")
@login_required
def show_collaboration(collaboration_id):
    return render_detail(collaboration_id)


# complete() and cancel() lock the collaboration row before they look at its deliverables.
LOCK_COLLABORATION_SQL = """SELECT collaboration_id FROM collaborations
                            WHERE collaboration_id = %(id)s FOR UPDATE"""


@bp.route("/collaborations/<int:collaboration_id>/complete", methods=["POST"])
@role_required("brand")
def complete(collaboration_id):
    """FR-10: only the brand, only an active collaboration with at least one deliverable,
    all of them approved. Payment status does not block completion (payments are recorded only)."""
    owner = owner_of_collaboration(collaboration_id)
    if owner is None:
        abort(404)
    if owner["brand_id"] != g.user["user_id"]:
        abort(403)
    with transaction():
        # Lock first, check in the next statement: a deliverable added or changed at the same moment is
        # either seen here or waits for this transaction (see trg_guard_collaboration_end in schema.sql).
        query_one(LOCK_COLLABORATION_SQL, {"id": collaboration_id})
        row = query_one(
            """UPDATE collaborations co
               SET status = 'completed', ended_at = now()
               WHERE co.collaboration_id = %(id)s
                 AND co.status = 'active'
                 AND EXISTS     (SELECT 1 FROM deliverables d WHERE d.collaboration_id = co.collaboration_id)
                 AND NOT EXISTS (SELECT 1 FROM deliverables d WHERE d.collaboration_id = co.collaboration_id
                                                                AND d.status <> 'approved')
               RETURNING co.collaboration_id""",
            {"id": collaboration_id})
    if row:
        flash("The collaboration is completed.", "success")
    else:
        flash("Not completed: the collaboration must be active and have at least one deliverable, "
              "all of them approved.", "error")
    return back_to(collaboration_id)


@bp.route("/collaborations/<int:collaboration_id>/cancel", methods=["POST"])
@role_required("brand", "creator")
def cancel(collaboration_id):
    """FR-10: either party cancels while no deliverable is approved. Pending payments become
    'failed' in the same transaction (design assumption from Milestone 2)."""
    owner = owner_of_collaboration(collaboration_id)
    if owner is None:
        abort(404)
    if g.user["user_id"] not in (owner["brand_id"], owner["creator_id"]):
        abort(403)
    try:
        with transaction():
            query_one(LOCK_COLLABORATION_SQL, {"id": collaboration_id})      # see complete()
            row = query_one(
                """UPDATE collaborations co
                   SET status = 'cancelled', ended_at = now()
                   WHERE co.collaboration_id = %(id)s
                     AND co.status = 'active'
                     AND NOT EXISTS (SELECT 1 FROM deliverables d
                                     WHERE d.collaboration_id = co.collaboration_id AND d.status = 'approved')
                   RETURNING co.collaboration_id""",
                {"id": collaboration_id})
            if row is None:
                raise Refused("Not cancelled: only an active collaboration without approved deliverables "
                              "can be cancelled.")
            failed = execute(
                """UPDATE payments
                   SET status = 'failed'
                   WHERE collaboration_id = %(id)s AND status = 'pending'""",
                {"id": collaboration_id})
    except Refused as refusal:
        flash(str(refusal), "error")
    else:
        flash(f"The collaboration is cancelled. {failed} pending payment(s) marked as failed.", "success")
    return back_to(collaboration_id)


# ── payments (FR-13, NFR-08) ────────────────────────────────────────────────────────────────

@bp.route("/collaborations/<int:collaboration_id>/delete", methods=["POST"])
@role_required("admin")
def delete_collaboration(collaboration_id):
    """Admin deletes a collaboration that was never used: no deliverables and no payments
    (Milestone 2 delete rule; M1 Admin role: non-paid records where referential integrity permits).
    The accepted source application or invitation is kept. Deliverables and payments reference the
    collaboration with ON DELETE RESTRICT, so a row added in the meantime also blocks the deletion."""
    if owner_of_collaboration(collaboration_id) is None:
        abort(404)
    try:
        deleted = query_one(
            """DELETE FROM collaborations co
               WHERE co.collaboration_id = %(id)s
                 AND NOT EXISTS (SELECT 1 FROM deliverables d WHERE d.collaboration_id = co.collaboration_id)
                 AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.collaboration_id = co.collaboration_id)
               RETURNING co.collaboration_id""",
            {"id": collaboration_id})
    except errors.ForeignKeyViolation:
        deleted = None
    if deleted is None:
        flash("Not deleted: only a collaboration without deliverables and payments can be deleted.", "error")
        return back_to(collaboration_id)
    flash(f"Collaboration #{collaboration_id} was deleted.", "success")
    return redirect(url_for("collaborations.list_collaborations"))


@bp.route("/collaborations/<int:collaboration_id>/payments", methods=["POST"])
@role_required("brand")
def record_payment(collaboration_id):
    """Record a payment only if paid + pending + amount <= agreed fee (FR-13, NFR-08).

    The collaboration row is locked with SELECT ... FOR UPDATE for the whole transaction. A second
    request for the same collaboration waits for the lock, then reads the new sum, so two concurrent
    requests can never both pass the check (verified by db/tests/payment_concurrency_test.py).
    """
    owner = owner_of_collaboration(collaboration_id)
    if owner is None:
        abort(404)
    if owner["brand_id"] != g.user["user_id"]:
        abort(403)
    form = {"amount": (request.form.get("amount") or "").strip(),
            "note": (request.form.get("note") or "").strip()}
    amount = parse_amount(form["amount"])
    if amount is None:
        flash("The payment was not recorded. Check the marked field.", "error")
        return render_detail(collaboration_id, form,
                             {"amount": "Enter a positive amount with at most two decimals."})
    if len(form["note"]) > 500:
        flash("The payment was not recorded. Check the marked field.", "error")
        return render_detail(collaboration_id, form,
                             {"note": "The note can have at most 500 characters."})
    try:
        with transaction():
            co = query_one(
                """SELECT agreed_fee, status
                   FROM collaborations
                   WHERE collaboration_id = %(id)s
                   FOR UPDATE""",
                {"id": collaboration_id})
            if co["status"] == "cancelled":
                raise Refused("No payments can be recorded for a cancelled collaboration.")
            used = query_one(
                """SELECT COALESCE(SUM(amount), 0) AS used
                   FROM payments
                   WHERE collaboration_id = %(id)s AND status IN ('paid', 'pending')""",
                {"id": collaboration_id})["used"]
            if used + amount > co["agreed_fee"]:
                raise CapExceeded(f"At most {co['agreed_fee'] - used} can still be recorded "
                                  f"(agreed fee {co['agreed_fee']}, already paid or pending {used}).")
            query_one(
                """INSERT INTO payments (collaboration_id, amount, note)
                   VALUES (%(id)s, %(amount)s, %(note)s)
                   RETURNING payment_id""",
                {"id": collaboration_id, "amount": amount, "note": form["note"] or None})
    except CapExceeded as refusal:                       # shown next to the amount field (NFR-06)
        flash("The payment was not recorded.", "error")
        return render_detail(collaboration_id, form, {"amount": str(refusal)})
    except Refused as refusal:
        flash(str(refusal), "error")
        return back_to(collaboration_id)
    flash(f"Payment of {amount} recorded as pending.", "success")
    return back_to(collaboration_id)


def set_payment_status(payment_id, new_status):
    """Guarded update pending -> paid / failed by the brand of the collaboration (FR-13).
    The trigger trg_protect_final_payments rejects any change to a paid or failed payment as well."""
    payment = query_one(
        """SELECT p.collaboration_id, ca.brand_id
           FROM payments p
           JOIN collaborations co ON co.collaboration_id = p.collaboration_id
           JOIN campaigns ca      ON ca.campaign_id = co.campaign_id
           WHERE p.payment_id = %(pid)s""",
        {"pid": payment_id})
    if payment is None:
        abort(404)
    if payment["brand_id"] != g.user["user_id"]:
        abort(403)
    if new_status == "paid":
        row = query_one(
            """UPDATE payments p
               SET status = 'paid', paid_at = now()
               WHERE p.payment_id = %(pid)s
                 AND p.status = 'pending'
                 AND EXISTS (SELECT 1 FROM collaborations co
                             WHERE co.collaboration_id = p.collaboration_id AND co.status <> 'cancelled')
               RETURNING p.amount""",
            {"pid": payment_id})
    else:
        row = query_one(
            """UPDATE payments p
               SET status = 'failed'
               WHERE p.payment_id = %(pid)s
                 AND p.status = 'pending'
               RETURNING p.amount""",
            {"pid": payment_id})
    if row:
        flash(f"Payment of {row['amount']} marked as {new_status}.", "success")
    else:
        flash("Nothing changed: only a pending payment of an active or completed collaboration can be changed.",
              "error")
    return back_to(payment["collaboration_id"])


@bp.route("/payments/<int:payment_id>/paid", methods=["POST"])
@role_required("brand")
def mark_paid(payment_id):
    return set_payment_status(payment_id, "paid")


@bp.route("/payments/<int:payment_id>/failed", methods=["POST"])
@role_required("brand")
def mark_failed(payment_id):
    return set_payment_status(payment_id, "failed")


@bp.route("/payments/<int:payment_id>/delete", methods=["POST"])
@role_required("admin")
def delete_payment(payment_id):
    """Admin deletes a pending or failed payment (M1 Admin role). A paid payment is a financial
    record: the trigger trg_protect_final_payments raises an exception and the row stays."""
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


@bp.route("/payments")
@role_required("creator", "brand", "admin")
def payment_history():
    """FR-13: a creator sees its own payment history (earnings), a brand the payments of its
    collaborations, an admin all payments. Totals cover all matching rows, not only this page."""
    status = request.args.get("status") or None
    page = page_number()
    if status is not None and status not in PAYMENT_STATUSES:
        flash("Choose a valid payment status.", "error")
        rows = []
    else:
        rows = query_all(
            """SELECT p.payment_id, p.amount, p.status, p.note, p.recorded_at, p.paid_at,
                      co.collaboration_id, ca.title AS campaign, b.company_name AS brand,
                      cr.display_name AS creator,
                      COUNT(*) OVER ()                                         AS total_rows,
                      SUM(p.amount) FILTER (WHERE p.status = 'paid') OVER ()    AS total_paid,
                      SUM(p.amount) FILTER (WHERE p.status = 'pending') OVER () AS total_pending,
                      SUM(p.amount) FILTER (WHERE p.status = 'failed') OVER ()  AS total_failed
               FROM payments p
               JOIN collaborations co ON co.collaboration_id = p.collaboration_id
               JOIN campaigns ca      ON ca.campaign_id = co.campaign_id
               JOIN brands b          ON b.brand_id = ca.brand_id
               JOIN creators cr       ON cr.creator_id = co.creator_id
               WHERE (%(role)s = 'admin'
                      OR (%(role)s = 'brand'   AND ca.brand_id = %(uid)s)
                      OR (%(role)s = 'creator' AND co.creator_id = %(uid)s))
                 AND (%(status)s::text IS NULL OR p.status = %(status)s)
               ORDER BY p.recorded_at DESC, p.payment_id DESC
               LIMIT %(limit)s OFFSET %(offset)s""",
            {"role": g.user["role"], "uid": g.user["user_id"], "status": status,
             "limit": PAGE_SIZE, "offset": (page - 1) * PAGE_SIZE})
    total_rows = rows[0]["total_rows"] if rows else 0
    totals = {k: (rows[0][k] or 0) if rows else 0 for k in ("total_paid", "total_pending", "total_failed")}
    return render_template("collaborations/payments.html", rows=rows, totals=totals, total_rows=total_rows,
                           page=page, has_next=page * PAGE_SIZE < total_rows, statuses=PAYMENT_STATUSES,
                           filters={"status": request.args.get("status", "")})


# ── Q-05: campaign report (FR-15) ───────────────────────────────────────────────────────────

# One row per campaign of a brand: collaborations, committed fees, paid / pending / outstanding money
# (from payments) and engagement (from the latest cumulative metric snapshot of each deliverable).
# Window functions give the totals over ALL campaigns while LIMIT/OFFSET returns one page (NFR-06).
Q05_SQL = """
    WITH pay AS (                 -- one row per collaboration, so no collaboration is counted twice
        SELECT collaboration_id,
               SUM(amount) FILTER (WHERE status = 'paid')    AS paid,
               SUM(amount) FILTER (WHERE status = 'pending') AS pending
        FROM payments
        GROUP BY collaboration_id
    ),
    latest AS (                   -- latest cumulative snapshot of each deliverable (never summed over days)
        SELECT DISTINCT ON (pm.deliverable_id)
               co.campaign_id, pm.views, pm.likes, pm.comments, pm.clicks
        FROM performance_metrics pm
        JOIN deliverables d    ON d.deliverable_id = pm.deliverable_id
        JOIN collaborations co ON co.collaboration_id = d.collaboration_id
        JOIN campaigns ca      ON ca.campaign_id = co.campaign_id
        WHERE ca.brand_id = %(brand_id)s
        ORDER BY pm.deliverable_id, pm.measured_on DESC
    ),
    engagement AS (
        SELECT campaign_id, SUM(views) AS views, SUM(likes) AS likes,
               SUM(comments) AS comments, SUM(clicks) AS clicks
        FROM latest
        GROUP BY campaign_id
    ),
    finance AS (
        SELECT ca.campaign_id, ca.title, ca.status, ca.budget,
               COUNT(co.collaboration_id) FILTER (WHERE co.status <> 'cancelled')      AS collaborations,
               COUNT(co.collaboration_id) FILTER (WHERE co.status = 'cancelled')       AS cancelled,
               COALESCE(SUM(co.agreed_fee) FILTER (WHERE co.status <> 'cancelled'), 0) AS committed,
               COALESCE(SUM(p.paid), 0)                                                AS paid,
               COALESCE(SUM(p.pending), 0)                                             AS pending,
               COALESCE(SUM(co.agreed_fee - COALESCE(p.paid, 0))
                        FILTER (WHERE co.status <> 'cancelled'), 0)                    AS outstanding
        FROM campaigns ca
        LEFT JOIN collaborations co ON co.campaign_id = ca.campaign_id
        LEFT JOIN pay p             ON p.collaboration_id = co.collaboration_id
        WHERE ca.brand_id = %(brand_id)s
        GROUP BY ca.campaign_id
    )
    SELECT f.campaign_id, f.title, f.status, f.budget, f.collaborations, f.cancelled,
           f.committed, f.paid, f.pending, f.outstanding,
           f.budget - f.committed                                           AS uncommitted_budget,
           COALESCE(e.views, 0) AS views, COALESCE(e.likes, 0) AS likes,
           COALESCE(e.comments, 0) AS comments, COALESCE(e.clicks, 0) AS clicks,
           ROUND(100.0 * (e.likes + e.comments) / NULLIF(e.views, 0), 2)   AS engagement_rate,
           COUNT(*) OVER ()                                                 AS total_campaigns,
           SUM(f.budget) OVER ()                                            AS total_budget,
           SUM(f.collaborations) OVER ()                                    AS total_collaborations,
           SUM(f.cancelled) OVER ()                                         AS total_cancelled,
           SUM(f.committed) OVER ()                                         AS total_committed,
           SUM(f.paid) OVER ()                                              AS total_paid,
           SUM(f.pending) OVER ()                                           AS total_pending,
           SUM(f.outstanding) OVER ()                                       AS total_outstanding,
           SUM(f.budget - f.committed) OVER ()                              AS total_uncommitted,
           SUM(COALESCE(e.views, 0)) OVER ()                                AS total_views,
           SUM(COALESCE(e.likes, 0) + COALESCE(e.comments, 0)) OVER ()      AS total_interactions,
           SUM(COALESCE(e.clicks, 0)) OVER ()                               AS total_clicks
    FROM finance f
    LEFT JOIN engagement e ON e.campaign_id = f.campaign_id
    ORDER BY f.outstanding DESC, f.campaign_id
    LIMIT %(limit)s OFFSET %(offset)s"""


@bp.route("/reports/finance")                     # older address, kept so existing links still work
@bp.route("/reports/campaigns")
@role_required("brand", "admin")
def finance_report():
    """Q-05 / FR-15: a brand sees its own campaigns; an admin chooses the brand (?brand_id=)."""
    brands = []
    if g.user["role"] == "brand":
        brand_id = g.user["user_id"]
    else:
        brands = query_all(
            """SELECT b.brand_id, b.company_name, u.email
               FROM brands b
               JOIN users u ON u.user_id = b.brand_id
               ORDER BY b.company_name, b.brand_id""")
        brand_id = parse_int(request.args.get("brand_id"))
        if brand_id is None:
            if request.args.get("brand_id"):
                flash("Choose a valid brand.", "error")
            brand_id = brands[0]["brand_id"] if brands else 0
    brand = query_one("SELECT brand_id, company_name FROM brands WHERE brand_id = %(id)s", {"id": brand_id})
    page = page_number()
    rows = query_all(Q05_SQL, {"brand_id": brand_id, "limit": PAGE_SIZE,
                               "offset": (page - 1) * PAGE_SIZE}) if brand else []
    total_campaigns = rows[0]["total_campaigns"] if rows else 0
    totals = rows[0] if rows else None
    total_rate = None
    if totals and totals["total_views"]:
        total_rate = round(Decimal(100) * totals["total_interactions"] / totals["total_views"], 2)
    return render_template("collaborations/finance.html", rows=rows, totals=totals, total_rate=total_rate,
                           brand=brand, brands=brands, page=page, total_campaigns=total_campaigns,
                           has_next=page * PAGE_SIZE < total_campaigns)
