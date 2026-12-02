"""TeamSQL · Creator–Brand Collaboration Platform · Flask entry point.
Shared by the whole team (set up by Emir Selim İslam).

Run (PowerShell, from the repository folder):
    pip install -r requirements.txt
    copy .env.example .env        # then put your own DATABASE_URL and SECRET_KEY into .env
    python app.py                 # or: flask --app app run --debug
Open http://127.0.0.1:5000
"""
import os
import secrets

from flask import Flask, render_template

import db
import security
from routes import register_blueprints

try:                                   # optional: read DATABASE_URL / SECRET_KEY from a .env file
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def create_app() -> Flask:
    app = Flask(__name__)
    app.config["DATABASE_URL"] = os.environ.get("DATABASE_URL")
    if not app.config["DATABASE_URL"]:
        raise RuntimeError("Set DATABASE_URL (see .env.example), e.g. "
                           "postgresql://postgres:PASSWORD@localhost:5432/teamsql")
    # Signs the session cookie. Without a fixed key, users are logged out on every restart.
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or secrets.token_hex(32)

    db.init_app(app)
    security.init_app(app)
    register_blueprints(app)

    @app.errorhandler(400)
    @app.errorhandler(401)
    @app.errorhandler(403)
    @app.errorhandler(404)
    def http_error(err):
        return render_template("error.html", error=err), err.code

    return app


app = create_app()

if __name__ == "__main__":
    app.run(debug=True)
