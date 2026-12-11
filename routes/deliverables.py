"""Deliverables, revision requests and performance metrics, and the reports Q-06 and Q-07.
Owner: Alperen Sağlam · FR-11, FR-12, FR-14 · NFR-06, NFR-07.

Who may do what (NFR-02). The brand and the creator are always taken from the logged-in user
(g.user), never from the URL. A missing row gives 404, someone else's row 403 (same policy as
routes/collaborations.py):
  * see a collaboration's deliverables, a deliverable, its revision history and metrics:
    the brand of the campaign, the creator, an admin
  * define, edit or delete (only while pending) a deliverable, approve it, request a revision: the brand
  * submit or resubmit the content link, add / correct / delete metric snapshots: the creator
  * Q-07 overdue deliverables and Q-06 top creators: a brand for its own campaigns, an admin for any brand

All SQL is in db/queries/deliverables_repository.py (NFR-07); every value is a bound parameter (NFR-03).
The repository's write statements are guarded updates (owner + expected old state in the WHERE
clause); when one changes no row, the page explains why instead of failing.

NFR-06: a form with a wrong value is shown again with the user's input and a message next to each
wrong field; lists show at most 20 rows per page.
"""
from __future__ import annotations

import importlib.util
import re
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from db import MAX_PAGE, get_db, page_number
from security import login_required, role_required


def _load_repository():
    """Load db/queries/deliverables_repository.py by its path. db/ is not a package on purpose:
    a db/__init__.py would shadow the shared db.py module."""
    path = Path(__file__).resolve().parents[1] / "db" / "queries" / "deliverables_repository.py"
    spec = importlib.util.spec_from_file_location("deliverables_repository", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


repo = _load_repository()

bp = Blueprint("deliverables", __name__)

STATUSES = ("pending", "submitted", "revision_requested", "approved")
MAX_TITLE = 150                       # deliverables.title VARCHAR(150)
MAX_TEXT = 2000                       # description and revision feedback (TEXT, kept readable)
MAX_URL = 500                         # deliverables.content_url VARCHAR(500)
MAX_DAYS_AHEAD = 730                  # a due date at most two years ahead catches typing mistakes
MAX_INTEGER = 2_147_483_647           # likes, comments, clicks: INTEGER
MAX_BIGINT = 9_223_372_036_854_775_807  # views: BIGINT
MAX_ID = MAX_INTEGER


# ── input checks (NFR-06) ───────────────────────────────────────────────────────────────────────

def parse_date(value):
    try:
        return date.fromisoformat((value or "").strip())
    except ValueError:
        return None


def parse_count(value, maximum):
    """A whole number written with digits only (0 … maximum), else None."""
    text = (value or "").strip()
    if not re.fullmatch(r"[0-9]{1,19}", text):
        return None
    number = int(text)
    return number if number <= maximum else None


def parse_id(value):
    text = (value or "").strip()
    if not re.fullmatch(r"[0-9]{1,10}", text):
        return None
    number = int(text)
    return number if 1 <= number <= MAX_ID else None


def is_web_url(url):
    """True only for absolute http(s) links. Anything else (javascript:, data:, relative paths) is
    never stored and never rendered as a link, which prevents stored XSS through href."""
    if not url or len(url) > MAX_URL or any(ch.isspace() or ord(ch) < 32 for ch in url):
        return False
    try:
        parts = urlsplit(url)
        return parts.scheme.lower() in ("http", "https") and bool(parts.hostname)
    except ValueError:
        return False


@bp.app_template_global()
def web_link(url):
    """In templates: the URL if it is safe to use as href, else None (then it is shown as text)."""
    return url if is_web_url(url) else None


def read_deliverable_form(today, current_due=None):
    """Title, description and due date of the define / edit form: (form, errors, due_date)."""
    form = {"title": (request.form.get("title") or "").strip(),
            "description": (request.form.get("description") or "").strip(),
            "due_date": (request.form.get("due_date") or "").strip()}
    errors = {}
    if not form["title"]:
        errors["title"] = "Enter a title."
    elif len(form["title"]) > MAX_TITLE:
        errors["title"] = f"The title can have at most {MAX_TITLE} characters."
    if len(form["description"]) > MAX_TEXT:
        errors["description"] = f"The description can have at most {MAX_TEXT} characters."
    due = parse_date(form["due_date"])
    if due is None:
        errors["due_date"] = "Enter a valid date (YYYY-MM-DD)."
    elif due != current_due and due < today:
        errors["due_date"] = f"The due date cannot be in the past (today is {today})."
    elif due != current_due and due > today + timedelta(days=MAX_DAYS_AHEAD):
        errors["due_date"] = "The due date can be at most two years ahead."
    return form, errors, due


def read_metric_form(with_day):
    """measured_on (when adding) and the four running totals: (form, errors, measured_on, values)."""
    names = (("measured_on",) if with_day else ()) + repo.METRIC_FIELDS
    form = {name: (request.form.get(name) or "").strip() for name in names}
    errors, values = {}, {}
    measured_on = None
    if with_day:
        measured_on = parse_date(form["measured_on"])
        if measured_on is None:
            errors["measured_on"] = "Enter a valid date (YYYY-MM-DD)."
    for name in repo.METRIC_FIELDS:
        maximum = MAX_BIGINT if name == "views" else MAX_INTEGER
        values[name] = parse_count(form[name], maximum)
        if values[name] is None:
            errors[name] = f"Enter a whole number from 0 to {maximum:,} (digits only, 0 if none)."
    return form, errors, measured_on, values


# ── access helpers (NFR-02) ─────────────────────────────────────────────────────────────────────

def roles_for(brand_id, creator_id):
    """(is_brand, is_creator) for the logged-in user; 403 for anyone else except an admin."""
    role, uid = g.user["role"], g.user["user_id"]
    is_brand = role == "brand" and brand_id == uid
    is_creator = role == "creator" and creator_id == uid
    if not (is_brand or is_creator or role == "admin"):
        abort(403)
    return is_brand, is_creator


def load_collaboration(collaboration_id):
    co = repo.get_collaboration(get_db(), collaboration_id)
    if co is None:
        abort(404)
    return (co, *roles_for(co["brand_id"], co["creator_id"]))


def load_deliverable(deliverable_id):
    d = repo.get_deliverable(get_db(), deliverable_id)
    if d is None:
        abort(404)
    return (d, *roles_for(d["brand_id"], d["creator_id"]))


def to_deliverable(deliverable_id):
    return redirect(url_for("deliverables.show_deliverable", deliverable_id=deliverable_id))


def named_page(name):
    """A ?<name>= page number (1 if missing or invalid, at most MAX_PAGE), for pages with two lists."""
    try:
        return min(MAX_PAGE, max(1, int(request.args.get(name, 1))))
    except (TypeError, ValueError):
        return 1


def pager(rows, page):
    total = rows[0]["total_rows"] if rows else 0
    return {"page": page, "total": total, "has_next": page * repo.PAGE_SIZE < total}


# ── lists ───────────────────────────────────────────────────────────────────────────────────────

@bp.route("/deliverables")
@login_required
def list_deliverables():
    """All deliverables the user works on: a brand those of its campaigns, a creator its own, an
    admin all; filter by status; 20 per page (NFR-06)."""
    status = request.args.get("status") or None
    page = page_number()
    if status is not None and status not in STATUSES:
        flash("Choose a valid status.", "error")
        rows = []
    else:
        rows = repo.list_deliverables(get_db(), g.user["role"], g.user["user_id"], status, page)
    waiting = repo.count_awaiting_review(get_db(), g.user["user_id"]) if g.user["role"] == "brand" else None
    return render_template("deliverables/list.html", rows=rows, statuses=STATUSES, waiting=waiting,
                           status=request.args.get("status", ""), **pager(rows, page))


def render_collaboration(co, is_brand, is_creator, form=None, errors=None):
    page = page_number()
    rows = repo.list_collaboration_deliverables(get_db(), co["collaboration_id"], page)
    return render_template("deliverables/collaboration.html", co=co, rows=rows, is_brand=is_brand,
                           is_creator=is_creator, today=repo.today(get_db()),
                           form=form or {}, errors=errors or {}, **pager(rows, page))


@bp.route("/collaborations/<int:collaboration_id>/deliverables")
@login_required
def collaboration_deliverables(collaboration_id):
    return render_collaboration(*load_collaboration(collaboration_id))


@bp.route("/collaborations/<int:collaboration_id>/deliverables", methods=["POST"])
@role_required("brand")
def create_deliverable(collaboration_id):
    """FR-11: the brand defines a deliverable on its active collaboration."""
    co, is_brand, is_creator = load_collaboration(collaboration_id)
    if not is_brand:
        abort(403)
    if co["status"] != "active":
        flash(f"Deliverables can only be added to an active collaboration; this one is {co['status']}.", "error")
        return redirect(url_for("deliverables.collaboration_deliverables", collaboration_id=collaboration_id))
    form, errors, due = read_deliverable_form(repo.today(get_db()))
    if errors:
        flash("The deliverable was not saved. Check the marked fields.", "error")
        return render_collaboration(co, is_brand, is_creator, form, errors)
    row = repo.create_deliverable(get_db(), g.user["user_id"], collaboration_id, form["title"],
                                  form["description"] or None, due)
    if row is None:                       # the collaboration ended or the date passed meanwhile
        flash("The deliverable was not saved: the collaboration is no longer active.", "error")
        return redirect(url_for("deliverables.collaboration_deliverables", collaboration_id=collaboration_id))
    flash(f"Deliverable \"{form['title']}\" defined; it is pending until the creator submits it.", "success")
    return to_deliverable(row["deliverable_id"])


# ── one deliverable ─────────────────────────────────────────────────────────────────────────────

def render_deliverable(deliverable_id, forms=None, errors=None):
    """The deliverable page. Its two lists are paged separately (NFR-06): ?rpage= for the revision
    history, ?mpage= for the metric snapshots."""
    d, is_brand, is_creator = load_deliverable(deliverable_id)
    conn = get_db()
    rpage, mpage = named_page("rpage"), named_page("mpage")
    revisions = repo.list_revisions(conn, deliverable_id, rpage)
    latest = revisions if rpage == 1 else repo.list_revisions(conn, deliverable_id, 1)
    metrics = repo.list_metrics(conn, deliverable_id, mpage) if d["status"] == "approved" else []
    return render_template("deliverables/detail.html", d=d, is_brand=is_brand, is_creator=is_creator,
                           revisions=revisions, latest_revision=latest[0] if latest else None,
                           revision_pager=pager(revisions, rpage), metrics=metrics,
                           metric_pager=pager(metrics, mpage),
                           today=repo.today(conn), forms=forms or {}, errors=errors or {})


@bp.route("/deliverables/<int:deliverable_id>")
@login_required
def show_deliverable(deliverable_id):
    return render_deliverable(deliverable_id)


def brand_deliverable(deliverable_id):
    d, is_brand, _ = load_deliverable(deliverable_id)
    if not is_brand:
        abort(403)
    return d


def creator_deliverable(deliverable_id):
    d, _, is_creator = load_deliverable(deliverable_id)
    if not is_creator:
        abort(403)
    return d


@bp.route("/deliverables/<int:deliverable_id>/edit", methods=["POST"])
@role_required("brand")
def edit_deliverable(deliverable_id):
    """FR-11: the brand changes title, description or due date while the deliverable is pending."""
    d = brand_deliverable(deliverable_id)
    form, errors, due = read_deliverable_form(repo.today(get_db()), current_due=d["due_date"])
    if errors:
        flash("The deliverable was not changed. Check the marked fields.", "error")
        return render_deliverable(deliverable_id, {"edit": form}, {"edit": errors})
    row = repo.update_deliverable(get_db(), g.user["user_id"], deliverable_id, form["title"],
                                  form["description"] or None, due)
    if row:
        flash("The deliverable was updated.", "success")
    else:
        flash("Not changed: only a pending deliverable of an active collaboration can be edited "
              "(the creator may have submitted it in the meantime).", "error")
    return to_deliverable(deliverable_id)


@bp.route("/deliverables/<int:deliverable_id>/delete", methods=["POST"])
@role_required("brand")
def delete_deliverable(deliverable_id):
    """FR-11: the brand deletes a deliverable only before the first submission."""
    d = brand_deliverable(deliverable_id)
    if repo.delete_deliverable(get_db(), g.user["user_id"], deliverable_id):
        flash(f"Deliverable \"{d['title']}\" was deleted.", "success")
        return redirect(url_for("deliverables.collaboration_deliverables", collaboration_id=d["collaboration_id"]))
    flash("Not deleted: a deliverable can only be deleted while it is pending (never submitted) "
          "and the collaboration is active.", "error")
    return to_deliverable(deliverable_id)


@bp.route("/deliverables/<int:deliverable_id>/submit", methods=["POST"])
@role_required("creator")
def submit_deliverable(deliverable_id):
    """FR-11: the creator submits the content link, or resubmits after a revision request."""
    creator_deliverable(deliverable_id)
    form = {"content_url": (request.form.get("content_url") or "").strip()}
    error = None
    if not form["content_url"]:
        error = "Enter the link to the published content."
    elif len(form["content_url"]) > MAX_URL:
        error = f"The link can have at most {MAX_URL} characters."
    elif not is_web_url(form["content_url"]):
        error = "Enter a full web address that starts with http:// or https:// (no spaces)."
    if error:
        flash("The content was not submitted. Check the marked field.", "error")
        return render_deliverable(deliverable_id, {"submit": form}, {"submit": {"content_url": error}})
    row = repo.submit_deliverable(get_db(), g.user["user_id"], deliverable_id, form["content_url"])
    if row:
        flash("Content submitted; the brand can now approve it or ask for a revision.", "success")
    else:
        flash("Not submitted: only a pending deliverable or one returned for revision can be submitted, "
              "and only while the collaboration is active.", "error")
    return to_deliverable(deliverable_id)


@bp.route("/deliverables/<int:deliverable_id>/approve", methods=["POST"])
@role_required("brand")
def approve_deliverable(deliverable_id):
    """FR-12: submitted -> approved (final)."""
    brand_deliverable(deliverable_id)
    if repo.approve_deliverable(get_db(), g.user["user_id"], deliverable_id):
        flash("Deliverable approved. The creator can now enter its performance metrics.", "success")
    else:
        flash("Not approved: only a submitted deliverable of an active collaboration can be approved "
              "(it may have been reviewed in the meantime).", "error")
    return to_deliverable(deliverable_id)


@bp.route("/deliverables/<int:deliverable_id>/revision", methods=["POST"])
@role_required("brand")
def request_revision(deliverable_id):
    """FR-12: submitted -> revision_requested plus one revision_requests row, in one transaction."""
    brand_deliverable(deliverable_id)
    form = {"feedback": (request.form.get("feedback") or "").strip()}
    error = None
    if not form["feedback"]:
        error = "Write what the creator should change."
    elif len(form["feedback"]) > MAX_TEXT:
        error = f"The feedback can have at most {MAX_TEXT} characters."
    if error:
        flash("No revision was requested. Check the marked field.", "error")
        return render_deliverable(deliverable_id, {"revision": form}, {"revision": {"feedback": error}})
    if repo.request_revision(get_db(), g.user["user_id"], deliverable_id, form["feedback"]):
        flash("Revision requested; the creator sees your feedback and can resubmit.", "success")
    else:
        flash("No revision was requested: only a submitted deliverable of an active collaboration can be "
              "returned (it may have been reviewed in the meantime).", "error")
    return to_deliverable(deliverable_id)


# ── performance metrics (FR-14) ─────────────────────────────────────────────────────────────────

@bp.route("/deliverables/<int:deliverable_id>/metrics", methods=["POST"])
@role_required("creator")
def add_metric(deliverable_id):
    d = creator_deliverable(deliverable_id)
    if d["status"] != "approved":
        flash("Metrics can only be entered for an approved deliverable.", "error")
        return to_deliverable(deliverable_id)
    form, errors, measured_on, values = read_metric_form(with_day=True)
    if not errors:
        try:
            row = repo.add_metric(get_db(), g.user["user_id"], deliverable_id, measured_on, **values)
        except repo.MetricRejected as rejected:
            errors[rejected.field] = rejected.message
        else:
            if row is None:
                flash("Metrics can only be entered for your own approved deliverables.", "error")
                return to_deliverable(deliverable_id)
            flash(f"Snapshot for {measured_on} saved.", "success")
            return to_deliverable(deliverable_id)
    flash("The snapshot was not saved. Check the marked fields.", "error")
    return render_deliverable(deliverable_id, {"metric": form}, {"metric": errors})


def creator_metric(metric_id):
    metric = repo.get_metric(get_db(), metric_id)
    if metric is None:
        abort(404)
    if not (g.user["role"] == "creator" and metric["creator_id"] == g.user["user_id"]):
        abort(403)
    return metric


@bp.route("/metrics/<int:metric_id>/edit", methods=["GET", "POST"])
@role_required("creator")
def edit_metric(metric_id):
    """FR-14: correct the numbers of a snapshot while the collaboration is active."""
    metric = creator_metric(metric_id)
    if metric["collaboration_status"] != "active":
        flash("This collaboration is completed, so its recorded metrics are final. "
              "You can still add newer snapshots.", "error")
        return to_deliverable(metric["deliverable_id"])
    form, errors = {name: metric[name] for name in repo.METRIC_FIELDS}, {}
    if request.method == "POST":
        form, errors, _, values = read_metric_form(with_day=False)
        if not errors:
            try:
                row = repo.update_metric(get_db(), g.user["user_id"], metric_id, **values)
            except repo.MetricRejected as rejected:
                errors[rejected.field] = rejected.message
            else:
                if row:
                    flash(f"Snapshot of {metric['measured_on']} updated.", "success")
                else:
                    flash("Not changed: the collaboration is no longer active.", "error")
                return to_deliverable(metric["deliverable_id"])
        flash("The snapshot was not changed. Check the marked fields.", "error")
    return render_template("deliverables/metric_edit.html", metric=metric, form=form, errors=errors)


@bp.route("/metrics/<int:metric_id>/delete", methods=["POST"])
@role_required("creator")
def delete_metric(metric_id):
    metric = creator_metric(metric_id)
    if repo.delete_metric(get_db(), g.user["user_id"], metric_id):
        flash(f"Snapshot of {metric['measured_on']} deleted.", "success")
    else:
        flash("Not deleted: metrics of a completed collaboration are final.", "error")
    return to_deliverable(metric["deliverable_id"])


# ── reports: Q-07 overdue deliverables, Q-06 creators above the campaign's engagement ───────────

def admin_brand_choice():
    """For an admin: all brands and the one chosen with ?brand_id= (default: the first)."""
    brands = repo.list_brands(get_db())
    brand_id = parse_id(request.args.get("brand_id"))
    if brand_id is None:
        if request.args.get("brand_id"):
            flash("Choose a valid brand.", "error")
        brand_id = brands[0]["brand_id"] if brands else None
    elif not any(b["brand_id"] == brand_id for b in brands):
        abort(404)
    return brands, brand_id


@bp.route("/reports/overdue-deliverables")
@role_required("brand", "admin")
def overdue_report():
    """Q-07: a brand's deliverables that are past their due date and still wait for the creator."""
    if g.user["role"] == "brand":
        brands, brand_id = [], g.user["user_id"]
    else:
        brands, brand_id = admin_brand_choice()
    page = page_number()
    conn = get_db()
    rows = repo.overdue_deliverables(conn, brand_id, page) if brand_id else []
    waiting = repo.count_awaiting_review(conn, brand_id) if brand_id else 0
    return render_template("deliverables/overdue.html", rows=rows, brands=brands, brand_id=brand_id,
                           waiting=waiting, today=repo.today(conn), **pager(rows, page))


@bp.route("/reports/top-creators")
@role_required("brand", "admin")
def top_creators_report():
    """Q-06: creators of one campaign whose engagement rate is above the campaign's rate."""
    conn = get_db()
    brands = []
    campaign = None
    campaign_id = parse_id(request.args.get("campaign_id"))
    if request.args.get("campaign_id") and campaign_id is None:
        flash("Choose a valid campaign.", "error")
    if campaign_id is not None:
        campaign = repo.get_campaign(conn, campaign_id)
        if campaign is None:
            abort(404)
        if g.user["role"] == "brand" and campaign["brand_id"] != g.user["user_id"]:
            abort(403)
    if g.user["role"] == "brand":
        brand_id = g.user["user_id"]
    elif campaign is not None:
        brands = repo.list_brands(conn)
        brand_id = campaign["brand_id"]
    else:
        brands, brand_id = admin_brand_choice()
    campaigns = repo.report_campaigns(conn, brand_id) if brand_id else []
    if campaign is None and campaigns:
        campaign = repo.get_campaign(conn, campaigns[0]["campaign_id"])
    page = page_number()
    rows, summary = [], None
    if campaign is not None:
        rows = repo.above_average_engagement(conn, brand_id, campaign["campaign_id"], page)
        summary = repo.campaign_engagement(conn, brand_id, campaign["campaign_id"])
    return render_template("deliverables/top_creators.html", rows=rows, summary=summary, campaign=campaign,
                           campaigns=campaigns, brands=brands, brand_id=brand_id, **pager(rows, page))
