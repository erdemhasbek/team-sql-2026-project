from flask import Blueprint, flash, redirect, render_template, request, url_for
from psycopg.errors import ForeignKeyViolation, UniqueViolation

from db import execute, query_all, query_one
from security import role_required

bp = Blueprint("niches", __name__)

NICHE_NAME_MAX = 60  # niches.name is VARCHAR(60)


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


# ── Admin: manage the niche list (create, rename, delete) ─────────────────────────────
# Niches are referenced by creator_niches and campaigns with ON DELETE RESTRICT, so the
# database itself refuses to delete a niche that is still in use; the route only turns
# that error into a message. Renaming keeps the niche_id, so every reference stays valid.

def _niche_name_from_form():
    """Return (name, error). Names are stored trimmed and in lower case, like the seeded list."""
    name = " ".join((request.form.get("name") or "").split()).lower()
    if not name:
        return None, "Niche name is required."
    if len(name) > NICHE_NAME_MAX:
        return None, f"Niche name can be at most {NICHE_NAME_MAX} characters."
    return name, None


@bp.route("/niches/new", methods=["POST"])
@role_required("admin")
def create_niche():
    name, error = _niche_name_from_form()
    if error:
        flash(error, "error")
        return redirect(url_for("niches.list_niches"))
    try:
        query_one(
            "INSERT INTO niches (name) VALUES (%(name)s) RETURNING niche_id",
            {"name": name},
        )
    except UniqueViolation:
        flash(f"A niche named '{name}' already exists.", "error")
        return redirect(url_for("niches.list_niches"))
    flash(f"Niche '{name}' added.", "success")
    return redirect(url_for("niches.list_niches"))


@bp.route("/niches/<int:niche_id>/rename", methods=["POST"])
@role_required("admin")
def rename_niche(niche_id: int):
    niche = query_one("SELECT niche_id, name FROM niches WHERE niche_id = %(id)s", {"id": niche_id})
    if niche is None:
        flash("Niche not found.", "error")
        return redirect(url_for("niches.list_niches"))
    name, error = _niche_name_from_form()
    if error:
        flash(error, "error")
        return redirect(url_for("niches.list_niches"))
    if name == niche["name"]:
        flash("The name is unchanged.", "success")
        return redirect(url_for("niches.list_niches"))
    try:
        execute(
            "UPDATE niches SET name = %(name)s WHERE niche_id = %(id)s",
            {"name": name, "id": niche_id},
        )
    except UniqueViolation:
        flash(f"A niche named '{name}' already exists.", "error")
        return redirect(url_for("niches.list_niches"))
    flash(f"Niche '{niche['name']}' renamed to '{name}'.", "success")
    return redirect(url_for("niches.list_niches"))


@bp.route("/niches/<int:niche_id>/delete", methods=["POST"])
@role_required("admin")
def delete_niche(niche_id: int):
    niche = query_one("SELECT niche_id, name FROM niches WHERE niche_id = %(id)s", {"id": niche_id})
    if niche is None:
        flash("Niche not found.", "error")
        return redirect(url_for("niches.list_niches"))
    try:
        execute("DELETE FROM niches WHERE niche_id = %(id)s", {"id": niche_id})
    except ForeignKeyViolation:
        flash(
            f"Niche '{niche['name']}' is used by creators or campaigns and cannot be deleted.",
            "error",
        )
        return redirect(url_for("niches.list_niches"))
    flash(f"Niche '{niche['name']}' deleted.", "success")
    return redirect(url_for("niches.list_niches"))
