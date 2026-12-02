"""Flask application factory (Creator–Brand Collaboration Platform).

Configuration comes from environment variables (or a local .env file, never committed):
    DATABASE_URL   postgresql://user:password@localhost:5432/teamsql
    SECRET_KEY     random string for signing the session cookie
"""
import os

from dotenv import load_dotenv
from flask import Flask

from . import db


def create_app():
    load_dotenv()
    app = Flask(__name__)
    app.config.update(
        DATABASE_URL=os.environ.get("DATABASE_URL", "postgresql:///teamsql"),
        SECRET_KEY=os.environ.get("SECRET_KEY", "dev-only-change-me"),
    )
    db.init_app(app)

    from .routes.main import bp as main_bp
    from .routes.deliverables import bp as deliverables_bp
    app.register_blueprint(main_bp)
    app.register_blueprint(deliverables_bp)
    return app
