"""Login state, access control and CSRF protection for every blueprint.
Shared by the whole team (set up by Emir Selim İslam).

init_app(app) makes these available everywhere:
  * g.user            the logged-in user as a dict (user_id, email, role, status) or None.
                      It is read from the database on every request, so a user who is suspended
                      or deleted meanwhile is logged out at the next click (FR-16).
  * csrf_token()      in templates: every POST form must contain
                      <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
  * has_endpoint()    in templates: True if a route exists (members push their parts separately)

Decorators for view functions (NFR-02):
  * @login_required          nobody logged in -> redirect to the login page
  * @role_required("brand")  logged in with another role -> 403 Forbidden
"""
import functools
import secrets

from flask import abort, current_app, flash, g, redirect, request, session, url_for

from db import query_one


def init_app(app):
    app.before_request(load_user_and_check_csrf)
    app.jinja_env.globals["csrf_token"] = csrf_token
    app.jinja_env.globals["has_endpoint"] = lambda endpoint: endpoint in current_app.view_functions


def csrf_token() -> str:
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(16)
    return session["csrf_token"]


def load_user_and_check_csrf():
    if request.endpoint == "static":
        return
    g.user = None
    user_id = session.get("user_id")
    if user_id is not None:
        user = query_one("SELECT user_id, email, role, status FROM users WHERE user_id = %(id)s",
                         {"id": user_id})
        if user is None or user["status"] != "active":
            session.clear()
        else:
            g.user = user
    if request.method == "POST":
        token = session.get("csrf_token")
        if not token or not secrets.compare_digest(token, request.form.get("csrf_token", "")):
            abort(400, "Invalid or missing form token. Reload the page and try again.")


def login_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if g.user is None:
            if "auth.login" not in current_app.view_functions:
                abort(401)
            flash("Please log in first.", "error")
            return redirect(url_for("auth.login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def role_required(*roles):
    def decorator(view):
        @functools.wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if g.user["role"] not in roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator
