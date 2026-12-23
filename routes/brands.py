from __future__ import annotations
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for


from db import PAGE_SIZE, execute, page_number, query_all, query_one
from security import role_required

bp = Blueprint("brands", __name__)

# Fixed industry list (same values as INDUSTRIES in seed.py), so Q-01 groups consistent names.
INDUSTRIES = ["Sports", "Food & Beverage", "Beauty", "Technology", "Fashion", "Travel",
              "Gaming", "Education", "Finance", "Automotive"]


def _validate_website(raw: str) -> tuple[str | None, str | None]:
    url = (raw or "").strip()
    if not url:
        return None, None
    if len(url) > 255:
        return None, "Website URL must be at most 255 characters."
    if not (url.startswith("http://") or url.startswith("https://")):
        return None, "Website URL must start with http:// or https://."
    return url, None


@bp.route("/brands")
def list_brands():
    page = min(page_number(), 10_000)
    offset = (page - 1) * PAGE_SIZE
    industry = (request.args.get("industry") or "").strip()

    industries = query_all(
        """
        SELECT DISTINCT b.industry
        FROM brands b
        JOIN users u ON u.user_id = b.brand_id
        WHERE u.status = 'active'
        ORDER BY b.industry
        """
    )

    if industry:
        total_row = query_one(
            """
            SELECT COUNT(*) AS cnt
            FROM brands b
            JOIN users u ON u.user_id = b.brand_id
            WHERE u.status = 'active' AND b.industry = %(industry)s
            """,
            {"industry": industry},
        )
        rows = query_all(
            """
            SELECT b.brand_id, b.company_name, b.industry, b.website, b.description
            FROM brands b
            JOIN users u ON u.user_id = b.brand_id
            WHERE u.status = 'active' AND b.industry = %(industry)s
            ORDER BY b.company_name
            LIMIT %(limit)s OFFSET %(offset)s
            """,
            {"industry": industry, "limit": PAGE_SIZE, "offset": offset},
        )
    else:
        total_row = query_one(
            """
            SELECT COUNT(*) AS cnt
            FROM brands b
            JOIN users u ON u.user_id = b.brand_id
            WHERE u.status = 'active'
            """
        )
        rows = query_all(
            """
            SELECT b.brand_id, b.company_name, b.industry, b.website, b.description
            FROM brands b
            JOIN users u ON u.user_id = b.brand_id
            WHERE u.status = 'active'
            ORDER BY b.company_name
            LIMIT %(limit)s OFFSET %(offset)s
            """,
            {"limit": PAGE_SIZE, "offset": offset},
        )

    total = total_row["cnt"] if total_row else 0
    has_next = offset + len(rows) < total

    return render_template(
        "brands/list.html",
        rows=rows,
        industries=[r["industry"] for r in industries],
        industry=industry,
        page=page,
        has_next=has_next,
        total=total,
    )


@bp.route("/brands/<int:brand_id>")
def public_profile(brand_id: int):
    brand = query_one(
        """
        SELECT b.brand_id, b.company_name, b.industry, b.website, b.description
        FROM brands b
        JOIN users u ON u.user_id = b.brand_id
        WHERE b.brand_id = %(brand_id)s AND u.status = 'active'
        """,
        {"brand_id": brand_id},
    )
    if brand is None:
        abort(404)

    page = min(page_number(), 10_000)
    offset = (page - 1) * PAGE_SIZE

    total_row = query_one(
        """
        SELECT COUNT(*) AS cnt
        FROM campaigns c
        WHERE c.brand_id = %(brand_id)s AND c.status = 'open'
        """,
        {"brand_id": brand_id},
    )

    open_campaigns = query_all(
        """
        SELECT c.campaign_id, c.title, n.name AS niche, c.budget, c.start_date, c.end_date,
               c.end_date >= CURRENT_DATE AS accepts_requests
        FROM campaigns c
        JOIN niches n ON n.niche_id = c.niche_id
        WHERE c.brand_id = %(brand_id)s AND c.status = 'open'
        ORDER BY c.created_at DESC, c.campaign_id DESC
        LIMIT %(limit)s OFFSET %(offset)s
        """,
        {"brand_id": brand_id, "limit": PAGE_SIZE, "offset": offset},
    )

    total = total_row["cnt"] if total_row else 0
    has_next = offset + len(open_campaigns) < total

    return render_template(
        "brands/detail.html",
        brand=brand,
        open_campaigns=open_campaigns,
        page=page,
        has_next=has_next,
    )


@bp.route("/brands/profile", methods=["GET", "POST"])
@role_required("brand")
def edit_profile():
    existing = query_one(
        """
        SELECT brand_id, company_name, industry, website, description
        FROM brands
        WHERE brand_id = %(brand_id)s
        """,
        {"brand_id": g.user["user_id"]},
    )

    if request.method == "POST":
        company_name = (request.form.get("company_name") or "").strip()
        industry = (request.form.get("industry") or "").strip()
        raw_website = request.form.get("website") or ""
        description = (request.form.get("description") or "").strip() or None

        form_data = {
            "brand_id": existing["brand_id"] if existing else None,
            "company_name": company_name,
            "industry": industry,
            "website": raw_website.strip(),
            "description": description or "",
        }

        if not company_name or len(company_name) > 150:
            flash("Company name is required (max 150 characters).", "error")
            return render_template("brands/edit.html", brand=form_data, industries=INDUSTRIES)

        if industry not in INDUSTRIES:
            flash("Please select an industry from the list.", "error")
            return render_template("brands/edit.html", brand=form_data, industries=INDUSTRIES)

        website, web_err = _validate_website(raw_website)
        if web_err:
            flash(web_err, "error")
            return render_template("brands/edit.html", brand=form_data, industries=INDUSTRIES)

        if existing is None:
            execute(
                """
                INSERT INTO brands (brand_id, company_name, industry, website, description)
                VALUES (%(brand_id)s, %(company_name)s, %(industry)s, %(website)s, %(description)s)
                """,
                {
                    "brand_id": g.user["user_id"],
                    "company_name": company_name,
                    "industry": industry,
                    "website": website,
                    "description": description,
                },
            )
            flash("Brand profile created.", "success")
        else:
            execute(
                """
                UPDATE brands
                SET company_name = %(company_name)s,
                    industry = %(industry)s,
                    website = %(website)s,
                    description = %(description)s
                WHERE brand_id = %(brand_id)s
                """,
                {
                    "brand_id": g.user["user_id"],
                    "company_name": company_name,
                    "industry": industry,
                    "website": website,
                    "description": description,
                },
            )
            flash("Brand profile updated.", "success")

        return redirect(url_for("brands.edit_profile"))

    return render_template("brands/edit.html", brand=existing, industries=INDUSTRIES)