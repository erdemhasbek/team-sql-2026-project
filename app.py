"""TeamSQL · Creator–Brand Collaboration Platform · Flask entry point.
Shared by the whole team (set up by Emir Selim İslam).

Run (PowerShell, from the repository folder):
    pip install -r requirements.txt
    copy .env.example .env        # then put your own DATABASE_URL and SECRET_KEY into .env
    python app.py                 # or: flask --app app run
Open http://127.0.0.1:5000. Set FLASK_DEBUG=1 in .env only on your own machine, never for the demo.
"""
import logging
import os

import psycopg
from flask import Flask, render_template
from werkzeug.exceptions import Conflict, HTTPException, InternalServerError, ServiceUnavailable

import db
import security
from routes import register_blueprints

try:                                   # optional: read DATABASE_URL / SECRET_KEY from a .env file
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

PLACEHOLDER_SECRET = "replace-with-a-long-random-string"     # the value in .env.example


def create_app() -> Flask:
    app = Flask(__name__)
    app.config["DATABASE_URL"] = os.environ.get("DATABASE_URL")
    if not app.config["DATABASE_URL"]:
        raise RuntimeError("Set DATABASE_URL (see .env.example), e.g. "
                           "postgresql://postgres:PASSWORD@localhost:5432/teamsql")
    # SECRET_KEY signs the session cookie. The repository is public, so a known or default key would
    # let anyone forge a cookie with another user_id; the app refuses to start without a private one.
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "")
    if len(app.config["SECRET_KEY"]) < 16 or app.config["SECRET_KEY"] == PLACEHOLDER_SECRET:
        raise RuntimeError("Set SECRET_KEY in .env to a private random value of at least 16 characters, "
                           "e.g. the output of: python -c \"import secrets; print(secrets.token_hex(32))\"")
    app.config["APP_TIMEZONE"] = os.environ.get("APP_TIMEZONE", "Europe/Istanbul")

    db.init_app(app)
    security.init_app(app)
    register_blueprints(app)
    register_error_pages(app)
    return app


def register_error_pages(app: Flask) -> None:
    """One error page for every failure, so users never see a stack trace (also with debug off)."""

    @app.errorhandler(HTTPException)
    def http_error(err):
        return render_template("error.html", error=err), err.code

    @app.errorhandler(psycopg.OperationalError)
    def database_unavailable(err):
        app.logger.exception("Database connection failed")
        error = ServiceUnavailable("The database is not reachable right now. Please try again in a moment.")
        return render_template("error.html", error=error), 503

    @app.errorhandler(psycopg.errors.RaiseException)
    def database_rule(err):
        # A guard trigger of schema.sql refused the change; the routes check the same rules first, so this
        # happens when two users change the same records at the same moment. The transaction was rolled back.
        message = (err.diag.message_primary or "a database rule refused this change").rstrip(".")
        error = Conflict(f"Not saved: {message}. Nothing was changed; reload the page to see the current state.")
        return render_template("error.html", error=error), 409

    @app.errorhandler(psycopg.Error)
    def database_error(err):
        # A route that expects an error (e.g. a foreign-key violation) catches it itself;
        # anything that reaches this handler is unexpected. The transaction was already rolled back.
        app.logger.exception("Unhandled database error")
        error = InternalServerError("The operation could not be completed and nothing was changed.")
        return render_template("error.html", error=error), 500

    @app.errorhandler(Exception)
    def unexpected_error(err):
        if isinstance(err, HTTPException):
            return http_error(err)
        if app.debug or app.testing:      # keep the debugger / test traceback on a developer machine
            raise err
        app.logger.exception("Unhandled error")
        return render_template("error.html", error=InternalServerError()), 500


logging.basicConfig(level=logging.INFO)
app = create_app()

if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG", "").lower() in ("1", "true", "yes"))
