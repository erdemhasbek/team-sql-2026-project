from __future__ import annotations
import bcrypt

from flask import Blueprint, flash, g, redirect, render_template, request, session, url_for
from psycopg.errors import UniqueViolation

from db import execute, query_one
from security import login_required

bp = Blueprint("auth", __name__)


def _normalize_email(raw: str) -> str | None:
    email = (raw or "").strip()
    if not email or len(email) > 255 or "@" not in email or not email.isascii():
        return None
    return email.lower()


def _validate_password(password: str) -> str | None:
    if len(password) < 8:
        return "Password must be at least 8 characters."
    if len(password.encode("utf-8")) > 72:
        return "Password must be at most 72 bytes."
    return None


def _hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def _check_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


def _safe_next_url(target: str | None) -> str:
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return url_for("main.index")


@bp.route("/register", methods=["GET", "POST"])
def register():
    if g.user is not None:
        return redirect(url_for("main.index"))

    if request.method == "POST":
        email = _normalize_email(request.form.get("email", ""))
        password = request.form.get("password", "")
        role = request.form.get("role", "").strip().lower()

        if email is None:
            flash("Please enter a valid ASCII e-mail address.", "error")
            return render_template("auth/register.html", email=request.form.get("email", ""), role=role)

        if role not in ("brand", "creator"):
            flash("Role must be either Brand or Creator.", "error")
            return render_template("auth/register.html", email=email, role=role)

        pw_err = _validate_password(password)
        if pw_err:
            flash(pw_err, "error")
            return render_template("auth/register.html", email=email, role=role)

        try:
            user = query_one(
                """
                INSERT INTO users (email, password_hash, role)
                VALUES (%(email)s, %(password_hash)s, %(role)s)
                RETURNING user_id, email, role, status
                """,
                {
                    "email": email,
                    "password_hash": _hash_password(password),
                    "role": role,
                },
            )
        except UniqueViolation:
            flash("An account with this e-mail already exists.", "error")
            return render_template("auth/register.html", email=email, role=role)

        session.clear()
        session["user_id"] = user["user_id"]
        flash("Account created successfully.", "success")
        return redirect(url_for("main.index"))

    return render_template("auth/register.html", email="", role="creator")


@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.user is not None:
        return redirect(url_for("main.index"))

    next_url = request.args.get("next") or request.form.get("next")

    if request.method == "POST":
        email = _normalize_email(request.form.get("email", ""))
        password = request.form.get("password", "")

        if email is None or not password:
            flash("Invalid e-mail or password.", "error")
            return render_template("auth/login.html", email=request.form.get("email", ""), next_url=next_url)

        user = query_one(
            """
            SELECT user_id, email, password_hash, role, status
            FROM users
            WHERE email = %(email)s
            """,
            {"email": email},
        )

        if user is None or not _check_password(password, user["password_hash"]):
            flash("Invalid e-mail or password.", "error")
            return render_template("auth/login.html", email=email, next_url=next_url)

        if user["status"] != "active":
            flash("This account is suspended. Please contact an administrator.", "error")
            return render_template("auth/login.html", email=email, next_url=next_url)

        session.clear()
        session["user_id"] = user["user_id"]
        flash("Logged in successfully.", "success")
        return redirect(_safe_next_url(next_url))

    return render_template("auth/login.html", email="", next_url=next_url)


@bp.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("main.index"))


@bp.route("/account", methods=["GET", "POST"])
@login_required
def account():
    if request.method == "POST":
        new_email = _normalize_email(request.form.get("email", ""))
        current_password = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")

        if new_email is None:
            flash("Please enter a valid ASCII e-mail address.", "error")
            return render_template("auth/account.html", email=request.form.get("email", ""))

        current_row = query_one(
            "SELECT password_hash FROM users WHERE user_id = %(id)s",
            {"id": g.user["user_id"]},
        )

        if new_password or new_email != g.user["email"]:
            if not _check_password(current_password, current_row["password_hash"]):
                flash("Current password is incorrect.", "error")
                return render_template("auth/account.html", email=new_email)

        if new_password:
            pw_err = _validate_password(new_password)
            if pw_err:
                flash(pw_err, "error")
                return render_template("auth/account.html", email=new_email)
            new_hash = _hash_password(new_password)
        else:
            new_hash = current_row["password_hash"]

        try:
            execute(
                """
                UPDATE users
                SET email = %(email)s, password_hash = %(password_hash)s
                WHERE user_id = %(id)s
                """,
                {
                    "email": new_email,
                    "password_hash": new_hash,
                    "id": g.user["user_id"],
                },
            )
        except UniqueViolation:
            flash("That e-mail address is already in use.", "error")
            return render_template("auth/account.html", email=new_email)

        flash("Account updated.", "success")
        return redirect(url_for("auth.account"))

    return render_template("auth/account.html", email=g.user["email"])