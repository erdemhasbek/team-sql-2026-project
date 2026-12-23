"""Creator profiles, campaign management and related search screens.

FR-03, FR-04, FR-05, FR-17, Q-02 and Q-03 belong to this module.
"""
import importlib.util
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for
from psycopg import errors
import psycopg

from db import PAGE_SIZE, get_db, page_number, query_all, query_one, transaction
from security import login_required, role_required


_repo_path = Path(__file__).resolve().parents[1] / "db" / "queries" / "creator_campaign_repository.py"
_repo_spec = importlib.util.spec_from_file_location("creator_campaign_repository", _repo_path)
repo = importlib.util.module_from_spec(_repo_spec)
assert _repo_spec.loader is not None
_repo_spec.loader.exec_module(repo)


bp = Blueprint("creator_campaigns", __name__)

PLATFORMS = ("instagram", "youtube", "tiktok", "twitch", "x", "other")
MAX_SQL_INTEGER = 2_147_483_647
MAX_CAMPAIGN_BUDGET = Decimal("9999999999.99")


def parse_decimal(value):
    try:
        number = Decimal((value or "").strip().replace(",", "."))
        if not number.is_finite() or number > MAX_CAMPAIGN_BUDGET:
            return None
        if number <= 0 or number != number.quantize(Decimal("0.01")):
            return None
    except (InvalidOperation, AttributeError):
        return None
    return number


def parse_budget_filter(value):
    if not value:
        return None
    try:
        number = Decimal(value.strip().replace(",", "."))
        if not number.is_finite() or number > MAX_CAMPAIGN_BUDGET:
            return None
        if number < 0 or number != number.quantize(Decimal("0.01")):
            return None
    except (InvalidOperation, AttributeError):
        return None
    return number


def parse_int(value, minimum=None, maximum=MAX_SQL_INTEGER):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if minimum is not None and number < minimum:
        return None
    if maximum is not None and number > maximum:
        return None
    return number


def parse_date(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def niche_choices():
    return query_all("SELECT niche_id, name FROM niches ORDER BY name")


@bp.route("/creators/profile", methods=["GET", "POST"])
@role_required("creator")
def creator_profile():
    creator_id = g.user["user_id"]

    if request.method == "POST":
        display_name = (request.form.get("display_name") or "").strip()
        bio = (request.form.get("bio") or "").strip() or None
        main_platform = request.form.get("main_platform")
        follower_count = parse_int(request.form.get("follower_count"), 0)
        niche_ids = []
        for value in request.form.getlist("niche_ids"):
            niche_id = parse_int(value, minimum=1)
            if niche_id is not None:
                niche_ids.append(niche_id)
        niche_ids = sorted(set(niche_ids))

        if not display_name or len(display_name) > 100:
            flash("A display name of at most 100 characters is required.", "error")
        elif main_platform not in PLATFORMS:
            flash("Choose a valid main platform.", "error")
        elif follower_count is None:
            flash("Follower count must be zero or a positive integer.", "error")
        else:
            try:
                with transaction():
                    repo.save_creator(
                        get_db(), creator_id, display_name, bio,
                        main_platform, follower_count, niche_ids,
                    )
            except PermissionError:
                abort(403)
            except (errors.ForeignKeyViolation, errors.UniqueViolation) as error:
                flash(f"Profile could not be saved: {error.diag.message_detail or error.diag.message_primary}",
                      "error")
            else:
                flash("Your creator profile was saved.", "success")
                return redirect(url_for("creator_campaigns.creator_profile"))

    creator = repo.public_creator(get_db(), creator_id)
    niches = niche_choices()
    selected = set()
    if creator:
        selected = {row["niche_id"] for row in query_all(
            "SELECT niche_id FROM creator_niches WHERE creator_id = %(id)s",
            {"id": creator_id},
        )}
    else:
        creator = {
            "creator_id": creator_id,
            "display_name": "",
            "bio": None,
            "main_platform": "instagram",
            "follower_count": 0,
            "niches": [],
        }
    return render_template(
        "creator_campaigns/creator_profile.html",
        creator=creator, niches=niches, selected=selected, has_profile=bool(creator["display_name"]),
        platforms=PLATFORMS,
    )


@bp.route("/creators/<int:creator_id>")
def public_creator_profile(creator_id):
    creator = repo.public_creator(get_db(), creator_id)
    if creator is None:
        abort(404)
    campaigns = None
    if g.user and g.user["role"] == "brand":
        # campaigns this creator can still be invited to (same rules as matching.invite)
        campaigns = query_all(
            """SELECT c.campaign_id, c.title, n.name AS niche
               FROM campaigns c JOIN niches n ON n.niche_id = c.niche_id
               WHERE c.brand_id = %(uid)s AND c.status = 'open' AND c.end_date >= CURRENT_DATE
                 AND NOT EXISTS (SELECT 1 FROM invitations i
                                 WHERE i.campaign_id = c.campaign_id AND i.creator_id = %(creator_id)s)
                 AND NOT EXISTS (SELECT 1 FROM collaborations co
                                 WHERE co.campaign_id = c.campaign_id AND co.creator_id = %(creator_id)s)
               ORDER BY c.title, c.campaign_id""",
            {"uid": g.user["user_id"], "creator_id": creator_id})
    return render_template("creator_campaigns/public_creator.html", creator=creator, campaigns=campaigns)


@bp.route("/brands/campaigns")
@role_required("brand")
def brand_campaigns():
    page = page_number()
    status = request.args.get("status")
    if status not in ("open", "closed"):
        status = None
    rows = query_all(
        """SELECT c.campaign_id, c.title, c.status, c.budget, c.start_date, c.end_date,
                  n.name AS niche,
                  count(a.application_id) AS application_count
           FROM campaigns c
           JOIN niches n ON n.niche_id = c.niche_id
           LEFT JOIN applications a ON a.campaign_id = c.campaign_id
           WHERE c.brand_id = %(uid)s
             AND (%(status)s::text IS NULL OR c.status = %(status)s)
           GROUP BY c.campaign_id, n.name
           ORDER BY c.created_at DESC, c.campaign_id DESC
           LIMIT %(limit)s OFFSET %(offset)s""",
        {"uid": g.user["user_id"], "status": status,
         "limit": PAGE_SIZE + 1, "offset": (page - 1) * PAGE_SIZE},
    )
    return render_template(
        "creator_campaigns/brand_campaigns.html",
        rows=rows[:PAGE_SIZE], has_next=len(rows) > PAGE_SIZE,
        page=page, status=status,
    )


def campaign_form_context():
    return niche_choices()


def read_campaign_form():
    title = (request.form.get("title") or "").strip()
    requirements = (request.form.get("requirements") or "").strip()
    niche_id = parse_int(request.form.get("niche_id"), minimum=1)
    budget = parse_decimal(request.form.get("budget"))
    start_date = parse_date(request.form.get("start_date"))
    end_date = parse_date(request.form.get("end_date"))
    return title, requirements, niche_id, budget, start_date, end_date


def validate_campaign(title, requirements, niche_id, budget, start_date, end_date):
    if not title or len(title) > 150:
        return "A title of at most 150 characters is required."
    if not requirements:
        return "Requirements are required."
    if niche_id is None:
        return "Choose a valid niche."
    if budget is None:
        return "Budget must be a positive amount with at most two decimals."
    if start_date is None or end_date is None:
        return "Choose valid start and end dates."
    if end_date < start_date:
        return "End date cannot be before start date."
    return None


@bp.route("/brands/campaigns/new", methods=["GET", "POST"])
@role_required("brand")
def campaign_create():
    niches = campaign_form_context()
    if request.method == "POST":
        title, requirements, niche_id, budget, start_date, end_date = read_campaign_form()
        error = validate_campaign(title, requirements, niche_id, budget, start_date, end_date)
        if error:
            flash(error, "error")
        else:
            try:
                row = repo.create_campaign(
                    get_db(), g.user["user_id"], niche_id, title, requirements,
                    budget, start_date, end_date,
                )
            except (errors.ForeignKeyViolation, errors.CheckViolation) as error:
                flash(f"Campaign could not be created: {error.diag.message_primary}", "error")
            else:
                if row is None:
                    abort(403)
                flash("Campaign created.", "success")
                return redirect(url_for("creator_campaigns.brand_campaign_detail",
                                        campaign_id=row["campaign_id"]))
    return render_template("creator_campaigns/campaign_form.html",
                           mode="create", niches=niches)


@bp.route("/brands/campaigns/<int:campaign_id>")
@role_required("brand")
def brand_campaign_detail(campaign_id):
    campaign = query_one(
        """SELECT c.*, n.name AS niche, b.company_name
           FROM campaigns c
           JOIN niches n ON n.niche_id = c.niche_id
           JOIN brands b ON b.brand_id = c.brand_id
           WHERE c.campaign_id = %(id)s AND c.brand_id = %(uid)s""",
        {"id": campaign_id, "uid": g.user["user_id"]},
    )
    if campaign is None:
        abort(404)
    return render_template("creator_campaigns/campaign_detail.html", campaign=campaign)


@bp.route("/brands/campaigns/<int:campaign_id>/edit", methods=["GET", "POST"])
@role_required("brand")
def campaign_edit(campaign_id):
    campaign = query_one(
        """SELECT c.* FROM campaigns c
           WHERE c.campaign_id = %(id)s AND c.brand_id = %(uid)s""",
        {"id": campaign_id, "uid": g.user["user_id"]},
    )
    if campaign is None:
        abort(404)
    niches = campaign_form_context()
    if request.method == "POST":
        title, requirements, niche_id, budget, start_date, end_date = read_campaign_form()
        error = validate_campaign(title, requirements, niche_id, budget, start_date, end_date)
        if error:
            flash(error, "error")
        else:
            try:
                row = repo.edit_campaign(
                    get_db(), g.user["user_id"], campaign_id, niche_id,
                    title, requirements, budget, start_date, end_date,
                )
            except (errors.ForeignKeyViolation, errors.CheckViolation) as error:
                flash(f"Campaign could not be updated: {error.diag.message_primary}", "error")
            except repo.BudgetBelowCommitments as error:
                flash(str(error), "error")
            else:
                if row is None:
                    abort(403)
                flash("Campaign updated.", "success")
                return redirect(url_for("creator_campaigns.brand_campaign_detail",
                                        campaign_id=campaign_id))
    return render_template("creator_campaigns/campaign_form.html",
                           mode="edit", campaign=campaign, niches=niches)


@bp.route("/brands/campaigns/<int:campaign_id>/<status>", methods=["POST"])
@role_required("brand")
def campaign_status(campaign_id, status):
    if status not in ("close", "reopen"):
        abort(404)
    database_status = "closed" if status == "close" else "open"
    current = None
    try:
        with transaction():
            row = repo.set_campaign_status(
                get_db(), g.user["user_id"], campaign_id, database_status,
            )
            if row is None:
                current = query_one(
                    """SELECT c.status
                       FROM campaigns c JOIN users u ON u.user_id=c.brand_id
                       WHERE c.campaign_id=%(id)s AND c.brand_id=%(uid)s
                         AND u.role='brand' AND u.status='active'""",
                    {"id": campaign_id, "uid": g.user["user_id"]},
                )
    except (psycopg.Error, ValueError) as error:
        flash(f"Campaign status could not be changed: {error}", "error")
        return redirect(url_for("creator_campaigns.brand_campaign_detail",
                                campaign_id=campaign_id))
    if row is None:
        if current is None:
            abort(403)
        if current["status"] == database_status:
            flash(
                "Campaign is already open." if database_status == "open" else "Campaign is already closed.",
                "info",
            )
            return redirect(url_for("creator_campaigns.brand_campaign_detail",
                                    campaign_id=campaign_id))
        abort(403)
    flash("Campaign reopened." if database_status == "open" else "Campaign closed.", "success")
    return redirect(url_for("creator_campaigns.brand_campaign_detail",
                            campaign_id=campaign_id))


@bp.route("/brands/campaigns/<int:campaign_id>/delete", methods=["POST"])
@role_required("brand")
def campaign_delete(campaign_id):
    try:
        with transaction():
            row = repo.delete_campaign(get_db(), g.user["user_id"], campaign_id)
    except errors.ForeignKeyViolation:
        flash("Campaign could not be deleted because applications, invitations or collaborations exist.",
              "error")
        return redirect(url_for("creator_campaigns.brand_campaign_detail",
                                campaign_id=campaign_id))
    if row is None:
        abort(403)
    flash("Campaign deleted.", "success")
    return redirect(url_for("creator_campaigns.brand_campaigns"))


@bp.route("/campaigns")
def campaign_search():
    niche_id = parse_int(request.args.get("niche_id"), minimum=1)
    min_budget = parse_budget_filter(request.args.get("min_budget"))
    max_budget = parse_budget_filter(request.args.get("max_budget"))
    start_from = parse_date(request.args.get("start_from"))
    end_to = parse_date(request.args.get("end_to"))
    keyword = (request.args.get("keyword") or "").strip()[:150] or None
    page = page_number()
    invalid_filter = False

    if request.args.get("niche_id") and niche_id is None:
        flash("Niche filter must be a valid integer.", "error")
        invalid_filter = True
    if request.args.get("min_budget") and min_budget is None:
        flash("Minimum budget is invalid.", "error")
        invalid_filter = True
    if request.args.get("max_budget") and max_budget is None:
        flash("Maximum budget is invalid.", "error")
        invalid_filter = True
    if request.args.get("start_from") and start_from is None:
        flash("Start date is invalid.", "error")
        invalid_filter = True
    if request.args.get("end_to") and end_to is None:
        flash("End date is invalid.", "error")
        invalid_filter = True
    if min_budget is not None and max_budget is not None and min_budget > max_budget:
        flash("Minimum budget cannot exceed maximum budget.", "error")
        invalid_filter = True

    params = {
        "niche_id": niche_id,
        "min_budget": min_budget,
        "max_budget": max_budget,
        "start_from": start_from,
        "end_to": end_to,
        "keyword": keyword,
        "offset": (page - 1) * PAGE_SIZE,
    }
    if invalid_filter:
        rows, total = [], 0
    else:
        rows = repo.search_campaigns(
            get_db(), niche_id=niche_id, min_budget=min_budget, max_budget=max_budget,
            start_from=start_from, end_to=end_to, keyword=keyword,
            offset=(page - 1) * PAGE_SIZE,
        )
        count = query_one(
            """SELECT count(*) AS total
               FROM campaigns c JOIN brands b ON b.brand_id=c.brand_id
               JOIN users u ON u.user_id=b.brand_id JOIN niches n ON n.niche_id=c.niche_id
               WHERE c.status='open' AND u.status='active'
                 AND c.end_date >= CURRENT_DATE
                 AND (%(niche_id)s::integer IS NULL OR c.niche_id=%(niche_id)s)
                 AND (%(min_budget)s::numeric IS NULL OR c.budget >= %(min_budget)s)
                 AND (%(max_budget)s::numeric IS NULL OR c.budget <= %(max_budget)s)
                 AND (%(start_from)s::date IS NULL OR c.start_date >= %(start_from)s)
                 AND (%(end_to)s::date IS NULL OR c.end_date <= %(end_to)s)
                 AND (%(keyword)s::text IS NULL OR
                      (c.title ILIKE '%%' || %(keyword)s || '%%'
                       OR c.requirements ILIKE '%%' || %(keyword)s || '%%'))""",
            params,
        )
        total = count["total"]
    return render_template(
        "creator_campaigns/campaign_search.html",
        rows=rows, niches=niche_choices(), page=page,
        total=total,
        has_next=(page * PAGE_SIZE) < total,
        filters={
            "niche_id": request.args.get("niche_id", ""),
            "min_budget": request.args.get("min_budget", ""),
            "max_budget": request.args.get("max_budget", ""),
            "start_from": request.args.get("start_from", ""),
            "end_to": request.args.get("end_to", ""),
            "keyword": request.args.get("keyword", ""),
        },
    )


@bp.route("/creators/search")
@role_required("brand")
def creator_search():
    niche_id = parse_int(request.args.get("niche_id"), minimum=1)
    platform = request.args.get("platform") or None
    min_followers = parse_int(request.args.get("min_followers"), 0)
    max_followers = parse_int(request.args.get("max_followers"), 0)
    invalid_filter = False

    if request.args.get("niche_id") and niche_id is None:
        flash("Niche filter must be a valid integer.", "error")
        invalid_filter = True
    if platform is not None and platform not in PLATFORMS:
        flash("Choose a valid platform.", "error")
        invalid_filter = True
        platform = None
    if request.args.get("min_followers") and min_followers is None:
        flash("Minimum followers must be a valid non-negative integer.", "error")
        invalid_filter = True
    if request.args.get("max_followers") and max_followers is None:
        flash("Maximum followers must be a valid non-negative integer.", "error")
        invalid_filter = True
    if min_followers is not None and max_followers is not None and min_followers > max_followers:
        flash("Minimum followers cannot be greater than maximum followers.", "error")
        invalid_filter = True
    page = page_number()
    if invalid_filter:
        rows, total = [], 0
    else:
        rows = repo.search_creators(
            get_db(), niche_id=niche_id, platform=platform,
            min_followers=min_followers, max_followers=max_followers,
            offset=(page - 1) * PAGE_SIZE,
        )
        count = query_one(
            """SELECT count(*) AS total
               FROM creators c JOIN users u ON u.user_id=c.creator_id
               WHERE u.status='active'
                 AND (%(platform)s::text IS NULL OR c.main_platform=%(platform)s)
                 AND (%(min)s::integer IS NULL OR c.follower_count >= %(min)s)
                 AND (%(max)s::integer IS NULL OR c.follower_count <= %(max)s)
                 AND (%(niche)s::integer IS NULL OR EXISTS (
                     SELECT 1 FROM creator_niches cn
                     WHERE cn.creator_id=c.creator_id AND cn.niche_id=%(niche)s))""",
            {"platform": platform, "min": min_followers,
             "max": max_followers, "niche": niche_id},
        )
        total = count["total"]
    return render_template(
        "creator_campaigns/creator_search.html",
        rows=rows, niches=niche_choices(), platforms=PLATFORMS, page=page,
        total=total, has_next=(page * PAGE_SIZE) < total,
        filters={
            "niche_id": request.args.get("niche_id", ""),
            "platform": request.args.get("platform", ""),
            "min_followers": request.args.get("min_followers", ""),
            "max_followers": request.args.get("max_followers", ""),
        },
    )


@bp.route("/brands/campaigns/<int:campaign_id>/invitable-creators")
@role_required("brand")
def invitable_creators(campaign_id):
    campaign = query_one(
        """SELECT c.campaign_id, c.title, c.status, c.niche_id,
                  c.end_date < CURRENT_DATE AS ended
           FROM campaigns c JOIN users u ON u.user_id=c.brand_id
           WHERE c.campaign_id=%(id)s AND c.brand_id=%(uid)s
             AND u.status='active'""",
        {"id": campaign_id, "uid": g.user["user_id"]},
    )
    if campaign is None:
        abort(404)
    if campaign["status"] != "open":
        flash("Only open campaigns can list invitable creators.", "error")
        return redirect(url_for("creator_campaigns.brand_campaign_detail", campaign_id=campaign_id))
    if campaign["ended"]:
        flash("This campaign has already ended.", "error")
        return redirect(url_for("creator_campaigns.brand_campaign_detail", campaign_id=campaign_id))

    raw_min_followers = request.args.get("min_followers")
    raw_max_followers = request.args.get("max_followers")
    min_followers = parse_int(raw_min_followers, 0)
    max_followers = parse_int(raw_max_followers, 0)
    invalid_filter = False
    if raw_min_followers and min_followers is None:
        flash("Minimum followers must be a valid non-negative integer.", "error")
        invalid_filter = True
    if raw_max_followers and max_followers is None:
        flash("Maximum followers must be a valid non-negative integer.", "error")
        invalid_filter = True
    min_followers = min_followers if min_followers is not None else 0
    max_followers = max_followers if max_followers is not None else MAX_SQL_INTEGER
    if min_followers > max_followers:
        flash("Minimum followers cannot be greater than maximum followers.", "error")
        invalid_filter = True
    page = page_number()
    if invalid_filter:
        rows, total = [], 0
    else:
        rows = repo.invitable_creators(
            get_db(), g.user["user_id"], campaign_id,
            min_followers=min_followers, max_followers=max_followers,
            offset=(page - 1) * PAGE_SIZE,
        )
        count = query_one(
            """SELECT count(*) AS total
               FROM campaigns c
               JOIN creator_niches cn ON cn.niche_id=c.niche_id
               JOIN creators cr ON cr.creator_id=cn.creator_id
               JOIN users u ON u.user_id=cr.creator_id
               WHERE c.campaign_id=%(id)s AND c.brand_id=%(uid)s
                 AND c.status='open' AND u.status='active'
                 AND c.end_date >= CURRENT_DATE
                 AND cr.follower_count >= %(min)s AND cr.follower_count <= %(max)s
                 AND NOT EXISTS (SELECT 1 FROM applications a
                                 WHERE a.campaign_id=c.campaign_id AND a.creator_id=cr.creator_id)
                 AND NOT EXISTS (SELECT 1 FROM invitations i
                                 WHERE i.campaign_id=c.campaign_id AND i.creator_id=cr.creator_id)
                 AND NOT EXISTS (SELECT 1 FROM collaborations co
                                 WHERE co.campaign_id=c.campaign_id AND co.creator_id=cr.creator_id)""",
            {"id": campaign_id, "uid": g.user["user_id"],
             "min": min_followers, "max": max_followers},
        )
        total = count["total"]
    return render_template(
        "creator_campaigns/invitable_creators.html",
        campaign=campaign, rows=rows, page=page,
        total=total, has_next=(page * PAGE_SIZE) < total,
        filters={"min_followers": request.args.get("min_followers", ""),
                 "max_followers": request.args.get("max_followers", "")},
    )
