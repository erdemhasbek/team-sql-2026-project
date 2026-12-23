"""Applications and invitations: how a creator and a brand agree to work together.
Owner: Erdem Hasbek. FR-06, FR-07, FR-08, FR-09, NFR-05 and the recruitment funnel Q-04.

Two ways to a collaboration:
  * application: a creator applies to an open campaign with a proposed fee (FR-06);
                 the brand accepts or rejects it (FR-07)
  * invitation:  a brand invites a creator to an open campaign with an offered fee (FR-08);
                 the creator accepts or declines it (FR-09)

Who may do what (NFR-02):
  creator  apply · edit / withdraw / delete own pending application · accept / decline own invitation
  brand    accept / reject applications to own campaigns · invite · edit / delete own pending invitation
  admin    nothing here (403); admins see collaborations in routes/collaborations.py

Rules enforced on every write (all values are %(name)s parameters, NFR-03):
  * only pending requests change; every status change is a guarded UPDATE (... AND status = 'pending'),
    so a double click or an old browser tab changes nothing the second time
  * apply / invite only to an open campaign whose end date has not passed, whose brand account is active,
    and only if the pair has no collaboration yet
  * one application and one invitation per campaign-creator pair (UNIQUE in schema.sql). A withdrawn,
    rejected, declined or cancelled request stays as history, so the pair cannot use that channel again;
    a deleted pending application is gone, so the creator may apply again (FR-06 lists both actions)
  * a fee is positive, has at most two decimals and is not above the campaign budget
  * budget cap (added after the Milestone 1 review): the agreed fees of the campaign's non-cancelled
    collaborations may never exceed the campaign budget

Accepting (NFR-05) is ONE transaction:
  1. lock the campaign row (FOR UPDATE): concurrent accepts of the same campaign run one after the other,
     so the budget check cannot be passed twice; closing the campaign waits as well
  2. lock the request row and check it is still pending with the fee the user saw on the page
  3. guarded UPDATE to 'accepted'
  4. create_from_application() / create_from_invitation() inserts the collaboration (Emir's module);
     agreed_fee is copied from the accepted request
  5. the pair's other pending request is set to 'cancelled'
Any refusal or database error rolls back every step.

Applying and inviting lock the campaign row FOR SHARE, so they wait for a running accept or close.
Without it a request could slip in after the campaign was closed (closing cancels pending requests)
or after a collaboration was created.
"""
from decimal import Decimal, InvalidOperation

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for
from psycopg import errors

from db import PAGE_SIZE, execute, page_number, query_all, query_one, transaction
from routes.collaborations import Refused, create_from_application, create_from_invitation
from security import role_required

bp = Blueprint("matching", __name__)

APPLICATION_STATUSES = ("pending", "accepted", "rejected", "withdrawn", "cancelled")
INVITATION_STATUSES = ("pending", "accepted", "declined", "cancelled")
MAX_FEE = Decimal("9999999999.99")           # NUMERIC(12,2)
MAX_TEXT = 1000                              # cover note / invitation message


# ── small helpers ──────────────────────────────────────────────────────────────────────────

def parse_fee(text):
    """A positive amount with at most two decimals ("1250", "1250.5", "1250,50"), else None."""
    try:
        fee = Decimal((text or "").strip().replace(",", "."))
    except InvalidOperation:
        return None
    if not fee.is_finite() or fee <= 0 or fee > MAX_FEE or fee != fee.quantize(Decimal("0.01")):
        return None
    return fee


def parse_int(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if 1 <= number <= 2_147_483_647 else None


def read_request_form(text_field):
    """Fee + free text of an application (cover_note) or invitation (message), with field errors."""
    form = {"fee": (request.form.get("fee") or "").strip(),
            "text": (request.form.get(text_field) or "").strip()}
    errors_ = {}
    fee = parse_fee(form["fee"])
    if fee is None:
        errors_["fee"] = "Enter a positive amount with at most two decimals, e.g. 1500 or 1500.50."
    if len(form["text"]) > MAX_TEXT:
        errors_["text"] = f"At most {MAX_TEXT} characters."
    return form, fee, errors_


def budget_error(fee, budget):
    if fee is not None and fee > budget:
        return f"The fee cannot be higher than the campaign budget ({budget})."
    return None


def back(default_endpoint, **values):
    """Return to the page the button was on (a local path sent by the form), else to a default page."""
    target = request.form.get("next") or ""
    if target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return redirect(target)
    return redirect(url_for(default_endpoint, **values))


# ── SQL (constant text; values are always parameters) ───────────────────────────────────────

# The campaign as a creator or brand sees it before applying / inviting.
CAMPAIGN_SQL = """
    SELECT c.campaign_id, c.brand_id, c.title, c.requirements, c.budget, c.start_date, c.end_date,
           c.status, n.name AS niche, b.company_name AS brand, bu.status AS brand_status,
           c.end_date < CURRENT_DATE AS ended,
           COALESCE((SELECT SUM(co.agreed_fee) FROM collaborations co
                     WHERE co.campaign_id = c.campaign_id AND co.status <> 'cancelled'), 0) AS committed
    FROM campaigns c
    JOIN niches n  ON n.niche_id = c.niche_id
    JOIN brands b  ON b.brand_id = c.brand_id
    JOIN users bu  ON bu.user_id = c.brand_id
    WHERE c.campaign_id = %(campaign_id)s"""

# Locks taken at the start of a write transaction (see the module docstring).
LOCK_CAMPAIGN_SHARE_SQL = """
    SELECT c.campaign_id, c.brand_id, c.status, c.budget, c.end_date < CURRENT_DATE AS ended,
           bu.status AS brand_status
    FROM campaigns c JOIN users bu ON bu.user_id = c.brand_id
    WHERE c.campaign_id = %(campaign_id)s
    FOR SHARE OF c"""

LOCK_CAMPAIGN_UPDATE_SQL = """
    SELECT c.campaign_id, c.brand_id, c.status, c.budget, c.end_date < CURRENT_DATE AS ended,
           bu.status AS brand_status
    FROM campaigns c JOIN users bu ON bu.user_id = c.brand_id
    WHERE c.campaign_id = %(campaign_id)s
    FOR UPDATE OF c"""

COMMITTED_SQL = """
    SELECT COALESCE(SUM(agreed_fee), 0) AS committed
    FROM collaborations
    WHERE campaign_id = %(campaign_id)s AND status <> 'cancelled'"""

PAIR_STATE_SQL = """
    SELECT (SELECT status FROM applications
            WHERE campaign_id = %(campaign_id)s AND creator_id = %(creator_id)s) AS application_status,
           (SELECT status FROM invitations
            WHERE campaign_id = %(campaign_id)s AND creator_id = %(creator_id)s) AS invitation_status,
           (SELECT proposed_fee FROM applications
            WHERE campaign_id = %(campaign_id)s AND creator_id = %(creator_id)s) AS proposed_fee,
           EXISTS (SELECT 1 FROM collaborations
                   WHERE campaign_id = %(campaign_id)s AND creator_id = %(creator_id)s) AS has_collaboration"""

APPLICATION_SQL = """
    SELECT a.application_id, a.campaign_id, a.creator_id, a.proposed_fee, a.cover_note, a.status,
           a.created_at, a.resolved_at, c.brand_id, c.title AS campaign, c.budget
    FROM applications a JOIN campaigns c ON c.campaign_id = a.campaign_id
    WHERE a.application_id = %(id)s"""

INVITATION_SQL = """
    SELECT i.invitation_id, i.campaign_id, i.creator_id, i.offered_fee, i.message, i.status,
           i.created_at, i.resolved_at, c.brand_id, c.title AS campaign, c.budget,
           cr.display_name AS creator
    FROM invitations i
    JOIN campaigns c ON c.campaign_id = i.campaign_id
    JOIN creators cr ON cr.creator_id = i.creator_id
    WHERE i.invitation_id = %(id)s"""

# Q-04 · recruitment funnel of the logged-in brand, one row per campaign, 20 per page.
# The CTE merges both request tables into one stream (UNION ALL); campaigns without any request
# still appear (LEFT JOIN). Acceptance rate = accepted / (accepted + rejected + declined): withdrawn
# and cancelled requests were never decided, so they are left out; NULL if nothing is decided yet.
Q04_SQL = """
    WITH requests AS (
        SELECT a.campaign_id, 'application' AS channel, a.status, a.proposed_fee AS fee
        FROM applications a JOIN campaigns c ON c.campaign_id = a.campaign_id
        WHERE c.brand_id = %(brand_id)s
        UNION ALL
        SELECT i.campaign_id, 'invitation' AS channel, i.status, i.offered_fee AS fee
        FROM invitations i JOIN campaigns c ON c.campaign_id = i.campaign_id
        WHERE c.brand_id = %(brand_id)s
    )
    SELECT ca.campaign_id, ca.title, ca.status AS campaign_status, ca.budget,
           COUNT(r.channel) FILTER (WHERE r.channel = 'application')               AS applications,
           COUNT(r.channel) FILTER (WHERE r.channel = 'invitation')                AS invitations,
           COUNT(r.channel) FILTER (WHERE r.status = 'pending')                    AS pending,
           COUNT(r.channel) FILTER (WHERE r.status = 'accepted')                   AS accepted,
           COUNT(r.channel) FILTER (WHERE r.status = 'rejected')                   AS rejected,
           COUNT(r.channel) FILTER (WHERE r.status = 'declined')                   AS declined,
           COUNT(r.channel) FILTER (WHERE r.status IN ('withdrawn', 'cancelled'))  AS withdrawn_or_cancelled,
           ROUND(100.0 * COUNT(r.channel) FILTER (WHERE r.status = 'accepted')
                 / NULLIF(COUNT(r.channel) FILTER (WHERE r.status IN ('accepted', 'rejected', 'declined')), 0),
                 1)                                                                AS acceptance_rate_pct,
           ROUND(AVG(r.fee) FILTER (WHERE r.channel = 'application'), 2)           AS avg_proposed_fee,
           ROUND(AVG(r.fee) FILTER (WHERE r.channel = 'invitation'), 2)            AS avg_offered_fee
    FROM campaigns ca
    LEFT JOIN requests r ON r.campaign_id = ca.campaign_id
    WHERE ca.brand_id = %(brand_id)s
    GROUP BY ca.campaign_id
    ORDER BY ca.created_at DESC, ca.campaign_id DESC
    LIMIT %(limit)s OFFSET %(offset)s"""


def load_campaign(campaign_id):
    campaign = query_one(CAMPAIGN_SQL, {"campaign_id": campaign_id})
    if campaign is None:
        abort(404)
    return campaign


def check_campaign_accepts_requests(campaign):
    """Reason why nobody can apply to / be invited to this campaign right now, or None."""
    if campaign["status"] != "open":
        return "This campaign is closed."
    if campaign["ended"]:
        return "This campaign has already ended."
    if campaign["brand_status"] != "active":
        return "This campaign's brand account is suspended."
    return None


def check_accept_allowed(campaign, fee, creator_active):
    """Reason why a request of this campaign cannot be accepted right now, or None.
    Must run inside the accept transaction, after LOCK_CAMPAIGN_UPDATE_SQL."""
    reason = check_campaign_accepts_requests(campaign)
    if reason:
        return reason
    if not creator_active:
        return "The creator's account is suspended."
    committed = query_one(COMMITTED_SQL, {"campaign_id": campaign["campaign_id"]})["committed"]
    if committed + fee > campaign["budget"]:
        return (f"Accepting would exceed the campaign budget: already committed {committed}, "
                f"this fee {fee}, budget {campaign['budget']} "
                f"(at most {campaign['budget'] - committed} can still be committed).")
    return None


def request_is_gone(kind, status):
    return f"Nothing changed: this {kind} is no longer pending (it is {status})."


# ═══════════════════════════════ creator: applications (FR-06) ═══════════════════════════════

@bp.route("/campaigns/<int:campaign_id>/apply", methods=["GET", "POST"])
@role_required("creator")
def apply(campaign_id):
    """FR-06: apply once to an open campaign; not if the pair already has a collaboration."""
    campaign = load_campaign(campaign_id)
    me = g.user["user_id"]
    has_profile = query_one("SELECT 1 AS ok FROM creators WHERE creator_id = %(id)s", {"id": me}) is not None
    pair = query_one(PAIR_STATE_SQL, {"campaign_id": campaign_id, "creator_id": me})
    form, form_errors = {"fee": "", "text": ""}, {}

    if request.method == "POST":
        form, fee, form_errors = read_request_form("cover_note")
        if "fee" not in form_errors and budget_error(fee, campaign["budget"]):
            form_errors["fee"] = budget_error(fee, campaign["budget"])
        if not has_profile:
            flash("Create your creator profile first, then apply.", "error")
        elif form_errors:
            flash("The application was not sent. Check the marked fields.", "error")
        else:
            try:
                with transaction():
                    locked = query_one(LOCK_CAMPAIGN_SHARE_SQL, {"campaign_id": campaign_id})
                    reason = check_campaign_accepts_requests(locked)
                    if reason:
                        raise Refused(reason)
                    state = query_one(PAIR_STATE_SQL, {"campaign_id": campaign_id, "creator_id": me})
                    if state["has_collaboration"]:
                        raise Refused("You already have a collaboration in this campaign.")
                    if state["application_status"] == "pending":
                        raise Refused("You have already applied to this campaign; you can edit that application.")
                    if state["application_status"]:
                        raise Refused(f"You cannot apply again: your application to this campaign was "
                                      f"{state['application_status']}.")
                    application = query_one(
                        """INSERT INTO applications (campaign_id, creator_id, proposed_fee, cover_note)
                           VALUES (%(campaign_id)s, %(creator_id)s, %(fee)s, %(note)s)
                           RETURNING application_id""",
                        {"campaign_id": campaign_id, "creator_id": me, "fee": fee, "note": form["text"] or None})
            except errors.UniqueViolation:             # the same creator applied twice at the same moment
                flash("You have already applied to this campaign.", "error")
            except Refused as refusal:
                flash(str(refusal), "error")
            else:
                flash(f"Application #{application['application_id']} sent. The brand will answer it.", "success")
                return redirect(url_for("matching.my_applications"))
            campaign = load_campaign(campaign_id)
            pair = query_one(PAIR_STATE_SQL, {"campaign_id": campaign_id, "creator_id": me})

    return render_template("matching/apply.html", campaign=campaign, pair=pair, has_profile=has_profile,
                           blocked=check_campaign_accepts_requests(campaign), form=form, form_errors=form_errors,
                           mode="apply")


@bp.route("/my/applications")
@role_required("creator")
def my_applications():
    """FR-06: the creator's own applications, 20 per page, optional status filter."""
    status = request.args.get("status") or None
    if status not in (None, *APPLICATION_STATUSES):
        flash("Choose a valid status.", "error")
        status = None
    page = page_number()
    rows = query_all(
        """SELECT a.application_id, a.campaign_id, c.title AS campaign, b.company_name AS brand,
                  c.brand_id, bu.status AS brand_status, c.status AS campaign_status, a.proposed_fee, a.cover_note, a.status,
                  a.created_at, a.resolved_at, co.collaboration_id
           FROM applications a
           JOIN campaigns c ON c.campaign_id = a.campaign_id
           JOIN brands b    ON b.brand_id = c.brand_id
           JOIN users bu    ON bu.user_id = c.brand_id
           LEFT JOIN collaborations co ON co.application_id = a.application_id
           WHERE a.creator_id = %(me)s
             AND (%(status)s::text IS NULL OR a.status = %(status)s)
           ORDER BY (a.status = 'pending') DESC, a.created_at DESC, a.application_id DESC
           LIMIT %(limit)s OFFSET %(offset)s""",
        {"me": g.user["user_id"], "status": status, "limit": PAGE_SIZE + 1, "offset": (page - 1) * PAGE_SIZE})
    return render_template("matching/my_applications.html", rows=rows[:PAGE_SIZE], has_next=len(rows) > PAGE_SIZE,
                           page=page, status=status, statuses=APPLICATION_STATUSES)


def own_application(application_id):
    application = query_one(APPLICATION_SQL, {"id": application_id})
    if application is None:
        abort(404)
    if application["creator_id"] != g.user["user_id"]:
        abort(403)
    return application


@bp.route("/applications/<int:application_id>/edit", methods=["GET", "POST"])
@role_required("creator")
def edit_application(application_id):
    """FR-06: change fee and cover note while the application is pending."""
    application = own_application(application_id)
    campaign = load_campaign(application["campaign_id"])
    form = {"fee": str(application["proposed_fee"]), "text": application["cover_note"] or ""}
    form_errors = {}
    if application["status"] != "pending":
        flash(request_is_gone("application", application["status"]), "error")
        return redirect(url_for("matching.my_applications"))
    if request.method == "POST":
        form, fee, form_errors = read_request_form("cover_note")
        if "fee" not in form_errors and budget_error(fee, campaign["budget"]):
            form_errors["fee"] = budget_error(fee, campaign["budget"])
        if form_errors:
            flash("The application was not changed. Check the marked fields.", "error")
        else:
            changed = execute(
                """UPDATE applications SET proposed_fee = %(fee)s, cover_note = %(note)s
                   WHERE application_id = %(id)s AND creator_id = %(me)s AND status = 'pending'""",
                {"fee": fee, "note": form["text"] or None, "id": application_id, "me": g.user["user_id"]})
            if changed:
                flash("Application updated.", "success")
            else:
                flash(request_is_gone("application", own_application(application_id)["status"]), "error")
            return redirect(url_for("matching.my_applications"))
    return render_template("matching/apply.html", campaign=campaign, application=application, pair=None,
                           has_profile=True, blocked=None, form=form, form_errors=form_errors, mode="edit")


@bp.route("/applications/<int:application_id>/withdraw", methods=["POST"])
@role_required("creator")
def withdraw_application(application_id):
    """FR-06: pending -> withdrawn. The record stays (the brand sees it); no new application afterwards."""
    own_application(application_id)
    changed = execute(
        """UPDATE applications SET status = 'withdrawn', resolved_at = now()
           WHERE application_id = %(id)s AND creator_id = %(me)s AND status = 'pending'""",
        {"id": application_id, "me": g.user["user_id"]})
    if changed:
        flash("Application withdrawn. It stays in your list; you cannot apply to this campaign again.", "success")
    else:
        flash(request_is_gone("application", own_application(application_id)["status"]), "error")
    return back("matching.my_applications")


@bp.route("/applications/<int:application_id>/delete", methods=["POST"])
@role_required("creator")
def delete_application(application_id):
    """FR-06: a pending application is removed completely, as if it had never been sent."""
    own_application(application_id)
    deleted = execute(
        """DELETE FROM applications
           WHERE application_id = %(id)s AND creator_id = %(me)s AND status = 'pending'""",
        {"id": application_id, "me": g.user["user_id"]})
    if deleted:
        flash("Application deleted. You may apply to this campaign again while it is open.", "success")
    else:
        flash(request_is_gone("application", own_application(application_id)["status"]), "error")
    return back("matching.my_applications")


# ═══════════════════════════════ brand: applications (FR-07) ═════════════════════════════════

def own_campaign(campaign_id):
    campaign = load_campaign(campaign_id)
    if campaign["brand_id"] != g.user["user_id"]:
        abort(403)
    return campaign


@bp.route("/brands/campaigns/<int:campaign_id>/applications")
@role_required("brand")
def campaign_applications(campaign_id):
    """FR-07: the applications of one of the brand's campaigns, pending first, 20 per page."""
    campaign = own_campaign(campaign_id)
    status = request.args.get("status") or None
    if status not in (None, *APPLICATION_STATUSES):
        flash("Choose a valid status.", "error")
        status = None
    page = page_number()
    rows = query_all(
        """SELECT a.application_id, a.creator_id, cr.display_name AS creator, cr.main_platform,
                  cr.follower_count, u.status AS creator_status, a.proposed_fee, a.cover_note, a.status,
                  a.created_at, a.resolved_at, co.collaboration_id,
                  (SELECT i.status FROM invitations i
                   WHERE i.campaign_id = a.campaign_id AND i.creator_id = a.creator_id) AS invitation_status
           FROM applications a
           JOIN creators cr ON cr.creator_id = a.creator_id
           JOIN users u     ON u.user_id = a.creator_id
           LEFT JOIN collaborations co ON co.application_id = a.application_id
           WHERE a.campaign_id = %(campaign_id)s
             AND (%(status)s::text IS NULL OR a.status = %(status)s)
           ORDER BY (a.status = 'pending') DESC, a.created_at, a.application_id
           LIMIT %(limit)s OFFSET %(offset)s""",
        {"campaign_id": campaign_id, "status": status, "limit": PAGE_SIZE + 1, "offset": (page - 1) * PAGE_SIZE})
    return render_template("matching/campaign_applications.html", campaign=campaign, rows=rows[:PAGE_SIZE],
                           has_next=len(rows) > PAGE_SIZE, page=page, status=status, statuses=APPLICATION_STATUSES,
                           blocked=check_campaign_accepts_requests(campaign))


@bp.route("/applications/<int:application_id>/accept", methods=["POST"])
@role_required("brand")
def accept_application(application_id):
    """FR-07 + NFR-05: accept -> exactly one collaboration -> the pair's pending invitation is cancelled.
    One transaction; see the module docstring for the steps and the locks."""
    application = query_one(APPLICATION_SQL, {"id": application_id})
    if application is None:
        abort(404)
    if application["brand_id"] != g.user["user_id"]:
        abort(403)
    seen_fee = parse_fee(request.form.get("seen_fee"))
    try:
        with transaction():
            campaign = query_one(LOCK_CAMPAIGN_UPDATE_SQL, {"campaign_id": application["campaign_id"]})
            current = query_one(
                """SELECT a.status, a.proposed_fee, u.status AS creator_status
                   FROM applications a JOIN users u ON u.user_id = a.creator_id
                   WHERE a.application_id = %(id)s
                   FOR UPDATE OF a""", {"id": application_id})
            if current is None:                                  # deleted by the creator in the meantime
                raise Refused("Nothing changed: this application was deleted in the meantime.")
            if current["status"] != "pending":
                raise Refused(request_is_gone("application", current["status"]))
            if seen_fee is None or current["proposed_fee"] != seen_fee:
                raise Refused(f"The creator changed the proposed fee to {current['proposed_fee']}. "
                              f"Check the new fee and accept again if you agree.")
            reason = check_accept_allowed(campaign, current["proposed_fee"], current["creator_status"] == "active")
            if reason:
                raise Refused(f"Not accepted: {reason}")
            query_one(
                """UPDATE applications SET status = 'accepted', resolved_at = now()
                   WHERE application_id = %(id)s AND status = 'pending'
                   RETURNING application_id""", {"id": application_id})
            collaboration = create_from_application(application_id)     # raises CollaborationExists (Refused)
            cancelled = execute(
                """UPDATE invitations SET status = 'cancelled', resolved_at = now()
                   WHERE campaign_id = %(campaign_id)s AND creator_id = %(creator_id)s AND status = 'pending'""",
                {"campaign_id": application["campaign_id"], "creator_id": application["creator_id"]})
    except Refused as refusal:
        flash(str(refusal), "error")
        return back("matching.campaign_applications", campaign_id=application["campaign_id"])
    extra = " The pending invitation to the same creator was cancelled." if cancelled else ""
    flash(f"Application accepted: collaboration #{collaboration['collaboration_id']} created.{extra}", "success")
    return redirect(url_for("collaborations.show_collaboration", collaboration_id=collaboration["collaboration_id"]))


@bp.route("/applications/<int:application_id>/reject", methods=["POST"])
@role_required("brand")
def reject_application(application_id):
    """FR-07: pending -> rejected, only for the brand that owns the campaign (guarded update)."""
    application = query_one(APPLICATION_SQL, {"id": application_id})
    if application is None:
        abort(404)
    if application["brand_id"] != g.user["user_id"]:
        abort(403)
    changed = execute(
        """UPDATE applications a SET status = 'rejected', resolved_at = now()
           FROM campaigns c
           WHERE a.application_id = %(id)s AND c.campaign_id = a.campaign_id
             AND c.brand_id = %(me)s AND a.status = 'pending'""",
        {"id": application_id, "me": g.user["user_id"]})
    if changed:
        flash("Application rejected.", "success")
    else:
        flash(request_is_gone("application", query_one(APPLICATION_SQL, {"id": application_id})["status"]), "error")
    return back("matching.campaign_applications", campaign_id=application["campaign_id"])


# ═══════════════════════════════ brand: invitations (FR-08) ══════════════════════════════════

@bp.route("/creators/<int:creator_id>/invite")
@role_required("brand")
def choose_campaign(creator_id):
    """The campaign chosen on a creator's profile (?campaign_id=) opens its invitation form."""
    campaign_id = parse_int(request.args.get("campaign_id"))
    if campaign_id is None:
        flash("Choose a campaign.", "error")
        return redirect(url_for("creator_campaigns.public_creator_profile", creator_id=creator_id))
    return redirect(url_for("matching.invite", campaign_id=campaign_id, creator_id=creator_id))


@bp.route("/brands/campaigns/<int:campaign_id>/invite/<int:creator_id>", methods=["GET", "POST"])
@role_required("brand")
def invite(campaign_id, creator_id):
    """FR-08: invite a creator to one of the brand's open campaigns; not if the pair has a collaboration."""
    campaign = own_campaign(campaign_id)
    creator = query_one(
        """SELECT cr.creator_id, cr.display_name, cr.main_platform, cr.follower_count, u.status
           FROM creators cr JOIN users u ON u.user_id = cr.creator_id
           WHERE cr.creator_id = %(id)s""", {"id": creator_id})
    if creator is None:
        abort(404)
    pair = query_one(PAIR_STATE_SQL, {"campaign_id": campaign_id, "creator_id": creator_id})
    form, form_errors = {"fee": "", "text": ""}, {}

    if request.method == "POST":
        form, fee, form_errors = read_request_form("message")
        if "fee" not in form_errors and budget_error(fee, campaign["budget"]):
            form_errors["fee"] = budget_error(fee, campaign["budget"])
        if form_errors:
            flash("The invitation was not sent. Check the marked fields.", "error")
        else:
            try:
                with transaction():
                    locked = query_one(LOCK_CAMPAIGN_SHARE_SQL, {"campaign_id": campaign_id})
                    reason = check_campaign_accepts_requests(locked)
                    if reason:
                        raise Refused(reason)
                    if query_one("SELECT status FROM users WHERE user_id = %(id)s",
                                 {"id": creator_id})["status"] != "active":
                        raise Refused("This creator's account is suspended.")
                    state = query_one(PAIR_STATE_SQL, {"campaign_id": campaign_id, "creator_id": creator_id})
                    if state["has_collaboration"]:
                        raise Refused("This creator already has a collaboration in this campaign.")
                    if state["invitation_status"] == "pending":
                        raise Refused("This creator is already invited; you can edit that invitation.")
                    if state["invitation_status"]:
                        raise Refused(f"You cannot invite this creator again: the invitation was "
                                      f"{state['invitation_status']}.")
                    invitation = query_one(
                        """INSERT INTO invitations (campaign_id, creator_id, offered_fee, message)
                           VALUES (%(campaign_id)s, %(creator_id)s, %(fee)s, %(message)s)
                           RETURNING invitation_id""",
                        {"campaign_id": campaign_id, "creator_id": creator_id, "fee": fee,
                         "message": form["text"] or None})
            except errors.UniqueViolation:
                flash("This creator is already invited to this campaign.", "error")
            except Refused as refusal:
                flash(str(refusal), "error")
            else:
                flash(f"Invitation #{invitation['invitation_id']} sent to {creator['display_name']}.", "success")
                return redirect(url_for("matching.brand_invitations", campaign_id=campaign_id))
            pair = query_one(PAIR_STATE_SQL, {"campaign_id": campaign_id, "creator_id": creator_id})

    blocked = check_campaign_accepts_requests(campaign)
    if not blocked and creator["status"] != "active":
        blocked = "This creator's account is suspended."
    return render_template("matching/invite.html", campaign=campaign, creator=creator, pair=pair, blocked=blocked,
                           form=form, form_errors=form_errors, mode="invite")


@bp.route("/brands/invitations")
@role_required("brand")
def brand_invitations():
    """FR-08: invitations sent by the brand, optional campaign / status filter, 20 per page."""
    status = request.args.get("status") or None
    if status not in (None, *INVITATION_STATUSES):
        flash("Choose a valid status.", "error")
        status = None
    campaign_id = parse_int(request.args.get("campaign_id"))
    page = page_number()
    rows = query_all(
        """SELECT i.invitation_id, i.campaign_id, c.title AS campaign, i.creator_id, cr.display_name AS creator,
                  i.offered_fee, i.message, i.status, i.created_at, i.resolved_at, co.collaboration_id
           FROM invitations i
           JOIN campaigns c ON c.campaign_id = i.campaign_id
           JOIN creators cr ON cr.creator_id = i.creator_id
           LEFT JOIN collaborations co ON co.invitation_id = i.invitation_id
           WHERE c.brand_id = %(me)s
             AND (%(campaign_id)s::integer IS NULL OR i.campaign_id = %(campaign_id)s)
             AND (%(status)s::text IS NULL OR i.status = %(status)s)
           ORDER BY (i.status = 'pending') DESC, i.created_at DESC, i.invitation_id DESC
           LIMIT %(limit)s OFFSET %(offset)s""",
        {"me": g.user["user_id"], "campaign_id": campaign_id, "status": status,
         "limit": PAGE_SIZE + 1, "offset": (page - 1) * PAGE_SIZE})
    return render_template("matching/brand_invitations.html", rows=rows[:PAGE_SIZE], has_next=len(rows) > PAGE_SIZE,
                           page=page, status=status, statuses=INVITATION_STATUSES, campaign_id=campaign_id)


def brands_invitation(invitation_id):
    invitation = query_one(INVITATION_SQL, {"id": invitation_id})
    if invitation is None:
        abort(404)
    if invitation["brand_id"] != g.user["user_id"]:
        abort(403)
    return invitation


@bp.route("/invitations/<int:invitation_id>/edit", methods=["GET", "POST"])
@role_required("brand")
def edit_invitation(invitation_id):
    """FR-08: change the offered fee and message while the invitation is pending."""
    invitation = brands_invitation(invitation_id)
    if invitation["status"] != "pending":
        flash(request_is_gone("invitation", invitation["status"]), "error")
        return redirect(url_for("matching.brand_invitations"))
    campaign = load_campaign(invitation["campaign_id"])
    form = {"fee": str(invitation["offered_fee"]), "text": invitation["message"] or ""}
    form_errors = {}
    if request.method == "POST":
        form, fee, form_errors = read_request_form("message")
        if "fee" not in form_errors and budget_error(fee, campaign["budget"]):
            form_errors["fee"] = budget_error(fee, campaign["budget"])
        if form_errors:
            flash("The invitation was not changed. Check the marked fields.", "error")
        else:
            changed = execute(
                """UPDATE invitations i SET offered_fee = %(fee)s, message = %(message)s
                   FROM campaigns c
                   WHERE i.invitation_id = %(id)s AND c.campaign_id = i.campaign_id
                     AND c.brand_id = %(me)s AND i.status = 'pending'""",
                {"fee": fee, "message": form["text"] or None, "id": invitation_id, "me": g.user["user_id"]})
            if changed:
                flash("Invitation updated.", "success")
            else:
                flash(request_is_gone("invitation", brands_invitation(invitation_id)["status"]), "error")
            return redirect(url_for("matching.brand_invitations", campaign_id=invitation["campaign_id"]))
    creator = {"creator_id": invitation["creator_id"], "display_name": invitation["creator"]}
    return render_template("matching/invite.html", campaign=campaign, creator=creator, invitation=invitation,
                           pair=None, blocked=None, form=form, form_errors=form_errors, mode="edit")


@bp.route("/invitations/<int:invitation_id>/delete", methods=["POST"])
@role_required("brand")
def delete_invitation(invitation_id):
    """FR-08: a pending invitation is removed completely."""
    invitation = brands_invitation(invitation_id)
    deleted = execute(
        """DELETE FROM invitations i USING campaigns c
           WHERE i.invitation_id = %(id)s AND c.campaign_id = i.campaign_id
             AND c.brand_id = %(me)s AND i.status = 'pending'""",
        {"id": invitation_id, "me": g.user["user_id"]})
    if deleted:
        flash("Invitation deleted.", "success")
    else:
        flash(request_is_gone("invitation", brands_invitation(invitation_id)["status"]), "error")
    return back("matching.brand_invitations", campaign_id=invitation["campaign_id"])


# ═══════════════════════════════ creator: invitations (FR-09) ════════════════════════════════

@bp.route("/my/invitations")
@role_required("creator")
def my_invitations():
    """FR-09: invitations received by the creator, pending first, 20 per page."""
    status = request.args.get("status") or None
    if status not in (None, *INVITATION_STATUSES):
        flash("Choose a valid status.", "error")
        status = None
    page = page_number()
    rows = query_all(
        """SELECT i.invitation_id, i.campaign_id, c.title AS campaign, b.company_name AS brand, c.brand_id,
                  c.budget, c.end_date, i.offered_fee, i.message, i.status, i.created_at, i.resolved_at,
                  co.collaboration_id
           FROM invitations i
           JOIN campaigns c ON c.campaign_id = i.campaign_id
           JOIN brands b    ON b.brand_id = c.brand_id
           LEFT JOIN collaborations co ON co.invitation_id = i.invitation_id
           WHERE i.creator_id = %(me)s
             AND (%(status)s::text IS NULL OR i.status = %(status)s)
           ORDER BY (i.status = 'pending') DESC, i.created_at DESC, i.invitation_id DESC
           LIMIT %(limit)s OFFSET %(offset)s""",
        {"me": g.user["user_id"], "status": status, "limit": PAGE_SIZE + 1, "offset": (page - 1) * PAGE_SIZE})
    return render_template("matching/my_invitations.html", rows=rows[:PAGE_SIZE], has_next=len(rows) > PAGE_SIZE,
                           page=page, status=status, statuses=INVITATION_STATUSES)


def creators_invitation(invitation_id):
    invitation = query_one(INVITATION_SQL, {"id": invitation_id})
    if invitation is None:
        abort(404)
    if invitation["creator_id"] != g.user["user_id"]:
        abort(403)
    return invitation


@bp.route("/invitations/<int:invitation_id>/accept", methods=["POST"])
@role_required("creator")
def accept_invitation(invitation_id):
    """FR-09 + NFR-05: accept -> exactly one collaboration -> the pair's pending application is cancelled."""
    invitation = creators_invitation(invitation_id)
    seen_fee = parse_fee(request.form.get("seen_fee"))
    try:
        with transaction():
            campaign = query_one(LOCK_CAMPAIGN_UPDATE_SQL, {"campaign_id": invitation["campaign_id"]})
            current = query_one(
                """SELECT status, offered_fee FROM invitations
                   WHERE invitation_id = %(id)s
                   FOR UPDATE""", {"id": invitation_id})
            if current is None:                                  # deleted by the brand in the meantime
                raise Refused("Nothing changed: this invitation was deleted in the meantime.")
            if current["status"] != "pending":
                raise Refused(request_is_gone("invitation", current["status"]))
            if seen_fee is None or current["offered_fee"] != seen_fee:
                raise Refused(f"The brand changed the offered fee to {current['offered_fee']}. "
                              f"Check the new offer and accept again if you agree.")
            reason = check_accept_allowed(campaign, current["offered_fee"], creator_active=True)
            if reason:
                raise Refused(f"Not accepted: {reason}")
            query_one(
                """UPDATE invitations SET status = 'accepted', resolved_at = now()
                   WHERE invitation_id = %(id)s AND creator_id = %(me)s AND status = 'pending'
                   RETURNING invitation_id""", {"id": invitation_id, "me": g.user["user_id"]})
            collaboration = create_from_invitation(invitation_id)       # raises CollaborationExists (Refused)
            cancelled = execute(
                """UPDATE applications SET status = 'cancelled', resolved_at = now()
                   WHERE campaign_id = %(campaign_id)s AND creator_id = %(creator_id)s AND status = 'pending'""",
                {"campaign_id": invitation["campaign_id"], "creator_id": invitation["creator_id"]})
    except Refused as refusal:
        flash(str(refusal), "error")
        return back("matching.my_invitations")
    extra = " Your pending application to the same campaign was cancelled." if cancelled else ""
    flash(f"Invitation accepted: collaboration #{collaboration['collaboration_id']} created.{extra}", "success")
    return redirect(url_for("collaborations.show_collaboration", collaboration_id=collaboration["collaboration_id"]))


@bp.route("/invitations/<int:invitation_id>/decline", methods=["POST"])
@role_required("creator")
def decline_invitation(invitation_id):
    """FR-09: pending -> declined (guarded update)."""
    creators_invitation(invitation_id)
    changed = execute(
        """UPDATE invitations SET status = 'declined', resolved_at = now()
           WHERE invitation_id = %(id)s AND creator_id = %(me)s AND status = 'pending'""",
        {"id": invitation_id, "me": g.user["user_id"]})
    if changed:
        flash("Invitation declined.", "success")
    else:
        flash(request_is_gone("invitation", creators_invitation(invitation_id)["status"]), "error")
    return back("matching.my_invitations")


# ═══════════════════════════════ Q-04: recruitment funnel ════════════════════════════════════

@bp.route("/brands/funnel")
@role_required("brand")
def funnel():
    """Q-04 (FR-07, FR-08): requests per campaign of the logged-in brand, 20 campaigns per page."""
    page = page_number()
    rows = query_all(Q04_SQL, {"brand_id": g.user["user_id"], "limit": PAGE_SIZE + 1,
                               "offset": (page - 1) * PAGE_SIZE})
    return render_template("matching/funnel.html", rows=rows[:PAGE_SIZE], has_next=len(rows) > PAGE_SIZE, page=page)
