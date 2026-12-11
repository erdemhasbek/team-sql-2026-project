"""Flask blueprints. Each team member keeps the routes of their own tables in their own module.

    main.py            home page with the database check                     (shared)
    auth.py            register, log in, log out, own account (users, FR-01)  Derya Karadeniz
    brands.py          brand profiles (FR-02) and public brand pages          Derya Karadeniz
    niches.py          niche list                                             Derya Karadeniz
    admin.py           user management (FR-16), platform report Q-01          Derya Karadeniz
    collaborations.py  collaborations and payments (FR-10, FR-13), Q-05       Emir Selim İslam
    creator_campaigns.py creator profiles, campaigns, search (FR-03–05, FR-17) Şükriye Ceren Örekli
    deliverables.py    deliverables, revisions, metrics (FR-11, FR-12, FR-14),
                       reports Q-06 and Q-07                                  Alperen Sağlam
    matching.py        applications and invitations (FR-06–FR-09, NFR-05),
                       recruitment funnel Q-04                                Erdem Hasbek

To add your part: create routes/<name>.py with  bp = Blueprint("<name>", __name__)  and add
"<name>" to MODULES below. Use query_all / query_one / execute / transaction from db.py with
%(name)s parameters, and login_required / role_required from security.py.

A module that has not been pushed yet is skipped, so the app runs with whatever parts exist.
"""
import importlib

MODULES = ("main", "auth", "brands", "niches", "admin", "collaborations",
           "creator_campaigns", "deliverables", "matching")


def register_blueprints(app):
    for name in MODULES:
        try:
            module = importlib.import_module(f"{__name__}.{name}")
        except ModuleNotFoundError as err:
            if err.name != f"{__name__}.{name}":       # a real missing package: show the error
                raise
            app.logger.info("routes/%s.py is not in the repository yet; skipped", name)
            continue
        app.register_blueprint(module.bp)
