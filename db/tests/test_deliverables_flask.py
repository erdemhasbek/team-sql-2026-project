"""Flask tests for deliverables, revision requests, performance metrics and the reports Q-06 / Q-07
(owner: Alperen Sağlam). FR-11, FR-12, FR-14, NFR-02 checks of these routes, NFR-06 field errors and
20 rows per page.

Run against a dedicated test database initialised with schema.sql (the same one the other Flask
tests use; its name must contain "test"):
    createdb teamsql_test
    psql -d teamsql_test -f schema.sql
    $env:TEST_DATABASE_URL = "postgresql://postgres:PASSWORD@localhost:5432/teamsql_test"   (bash: export ...)
    python db/tests/test_deliverables_flask.py

Each test creates its own rows (e-mails ending in @example.invalid) and deletes them afterwards.
Logging in writes user_id and csrf_token into the session, like the other teams' Flask tests.
"""
import os
import re
import sys
import unittest
import uuid
from datetime import timedelta
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[2]
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "postgresql:///teamsql_test")
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ.setdefault("SECRET_KEY", "deliverables-flask-test-secret")
sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402


def sql(query, params=None, fetch="one"):
    with psycopg.connect(TEST_DATABASE_URL, row_factory=dict_row, autocommit=True,
                         options="-c TimeZone=Europe/Istanbul") as conn:
        cur = conn.execute(query, params)
        if fetch == "one":
            return cur.fetchone() if cur.description else None
        return cur.fetchall()


class DeliverablesFlaskTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        name = sql("SELECT current_database() AS name")["name"]
        if "test" not in name.lower():
            raise RuntimeError("These tests must use a dedicated test database (its name must contain 'test').")
        cls.app = create_app()
        cls.app.config.update(TESTING=True)
        cls.today = sql("SELECT CURRENT_DATE AS today")["today"]

    # ── fixtures ──────────────────────────────────────────────────────────────────────────
    def setUp(self):
        self.client = self.app.test_client()
        self.user_ids, self.niche_ids, self.campaign_ids = [], [], []
        self.niche_id = self.create_niche()
        self.brand_id = self.create_brand("Deliverables Test Brand")
        self.other_brand_id = self.create_brand("Other Deliverables Brand")
        self.creator_id = self.create_creator("Deliverables Test Creator")
        self.other_creator_id = self.create_creator("Other Deliverables Creator")
        self.admin_id = self.create_user("admin")
        self.campaign_id = self.create_campaign(self.brand_id)
        self.collaboration_id = self.create_collaboration(self.campaign_id, self.creator_id)

    def tearDown(self):
        with psycopg.connect(TEST_DATABASE_URL) as conn:          # one transaction
            conn.execute("SET session_replication_role = replica")   # cleanup: skip the guard triggers of schema.sql
            conn.execute("""DELETE FROM performance_metrics pm USING deliverables d, collaborations co
                            WHERE pm.deliverable_id = d.deliverable_id
                              AND d.collaboration_id = co.collaboration_id AND co.campaign_id = ANY(%s)""",
                         (self.campaign_ids,))
            conn.execute("""DELETE FROM revision_requests r USING deliverables d, collaborations co
                            WHERE r.deliverable_id = d.deliverable_id
                              AND d.collaboration_id = co.collaboration_id AND co.campaign_id = ANY(%s)""",
                         (self.campaign_ids,))   # replica mode skips ON DELETE CASCADE
            conn.execute("""DELETE FROM deliverables d USING collaborations co
                            WHERE d.collaboration_id = co.collaboration_id AND co.campaign_id = ANY(%s)""",
                         (self.campaign_ids,))
            conn.execute("DELETE FROM collaborations WHERE campaign_id = ANY(%s)", (self.campaign_ids,))
            conn.execute("DELETE FROM applications WHERE campaign_id = ANY(%s)", (self.campaign_ids,))
            conn.execute("DELETE FROM campaigns WHERE campaign_id = ANY(%s)", (self.campaign_ids,))
            conn.execute("DELETE FROM creators WHERE creator_id = ANY(%s)", (self.user_ids,))
            conn.execute("DELETE FROM brands WHERE brand_id = ANY(%s)", (self.user_ids,))
            conn.execute("DELETE FROM users WHERE user_id = ANY(%s)", (self.user_ids,))
            conn.execute("DELETE FROM niches WHERE niche_id = ANY(%s)", (self.niche_ids,))

    def create_user(self, role):
        user_id = sql("INSERT INTO users (email, password_hash, role) VALUES (%s, %s, %s) RETURNING user_id",
                      (f"alperen-{uuid.uuid4().hex}@example.invalid", "test-only-not-a-login-hash", role))["user_id"]
        self.user_ids.append(user_id)
        return user_id

    def create_niche(self):
        niche_id = sql("INSERT INTO niches (name) VALUES (%s) RETURNING niche_id",
                       (f"Deliverables test {uuid.uuid4().hex[:12]}",))["niche_id"]
        self.niche_ids.append(niche_id)
        return niche_id

    def create_brand(self, name):
        brand_id = self.create_user("brand")
        sql("INSERT INTO brands (brand_id, company_name, industry) VALUES (%s, %s, 'Testing')",
            (brand_id, f"{name} {uuid.uuid4().hex[:6]}"))
        return brand_id

    def create_creator(self, name):
        creator_id = self.create_user("creator")
        sql("INSERT INTO creators (creator_id, display_name, main_platform) VALUES (%s, %s, 'youtube')",
            (creator_id, name))
        return creator_id

    def create_campaign(self, brand_id, title="Deliverables test campaign"):
        campaign_id = sql(
            """INSERT INTO campaigns (brand_id, niche_id, title, requirements, budget, start_date, end_date)
               VALUES (%s, %s, %s, 'Test', 50000, %s, %s) RETURNING campaign_id""",
            (brand_id, self.niche_id, title, self.today, self.today + timedelta(days=30)))["campaign_id"]
        self.campaign_ids.append(campaign_id)
        return campaign_id

    def create_collaboration(self, campaign_id, creator_id, fee=1000):
        application_id = sql(
            """INSERT INTO applications (campaign_id, creator_id, proposed_fee, status, resolved_at)
               VALUES (%s, %s, %s, 'accepted', now()) RETURNING application_id""",
            (campaign_id, creator_id, fee))["application_id"]
        return sql("""INSERT INTO collaborations (campaign_id, creator_id, application_id, agreed_fee)
                      VALUES (%s, %s, %s, %s) RETURNING collaboration_id""",
                   (campaign_id, creator_id, application_id, fee))["collaboration_id"]

    def add_deliverable(self, status="pending", due_in_days=7, collaboration_id=None, approved_days_ago=5,
                        content_url="https://social.example.com/p/1", title="Test video"):
        submitted = status != "pending"
        return sql(
            """INSERT INTO deliverables (collaboration_id, title, due_date, content_url, status,
                                         submitted_at, approved_at)
               VALUES (%(co)s, %(title)s, %(due)s, %(url)s, %(status)s,
                       CASE WHEN %(submitted)s THEN now() - make_interval(days => %(days)s + 1) END,
                       CASE WHEN %(approved)s THEN now() - make_interval(days => %(days)s) END)
               RETURNING deliverable_id""",
            {"co": collaboration_id or self.collaboration_id, "title": title,
             "due": self.today + timedelta(days=due_in_days), "url": content_url if submitted else None,
             "status": status, "submitted": submitted, "approved": status == "approved",
             "days": approved_days_ago})["deliverable_id"]

    def add_snapshot(self, deliverable_id, days_ago, views, likes=0, comments=0, clicks=0):
        return sql("""INSERT INTO performance_metrics (deliverable_id, measured_on, views, likes, comments, clicks)
                      VALUES (%s, %s, %s, %s, %s, %s) RETURNING performance_metric_id""",
                   (deliverable_id, self.today - timedelta(days=days_ago), views, likes, comments, clicks)
                   )["performance_metric_id"]

    def deliverable(self, deliverable_id):
        return sql("SELECT * FROM deliverables WHERE deliverable_id = %s", (deliverable_id,))

    def set_collaboration_status(self, status):
        sql("UPDATE collaborations SET status = %s, ended_at = now() WHERE collaboration_id = %s",
            (status, self.collaboration_id))

    def login(self, user_id):
        with self.client.session_transaction() as session:
            session["user_id"] = user_id
            session["csrf_token"] = "test-token"

    def post_as(self, user_id, path, data=None):
        self.login(user_id)
        return self.client.post(path, data={"csrf_token": "test-token", **(data or {})})

    def get_as(self, user_id, path):
        self.login(user_id)
        return self.client.get(path)

    def html_as(self, user_id, path):
        response = self.get_as(user_id, path)
        self.assertEqual(response.status_code, 200, path)
        return response.get_data(as_text=True)

    # ── NFR-02: who may see and do what ───────────────────────────────────────────────────
    def test_guest_is_sent_to_login(self):
        did = self.add_deliverable()
        for path in ("/deliverables", f"/deliverables/{did}",
                     f"/collaborations/{self.collaboration_id}/deliverables", "/reports/overdue-deliverables"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 302, path)
            self.assertIn("/login", response.headers["Location"])

    def test_parties_and_admin_see_deliverables_others_get_403_missing_404(self):
        did = self.add_deliverable()
        paths = (f"/collaborations/{self.collaboration_id}/deliverables", f"/deliverables/{did}")
        for user_id in (self.brand_id, self.creator_id, self.admin_id):
            for path in paths:
                self.assertEqual(self.get_as(user_id, path).status_code, 200, (user_id, path))
        for user_id in (self.other_brand_id, self.other_creator_id):
            for path in paths:
                self.assertEqual(self.get_as(user_id, path).status_code, 403, (user_id, path))
        self.assertEqual(self.get_as(self.brand_id, "/deliverables/2147483000").status_code, 404)
        self.assertEqual(self.get_as(self.brand_id, "/collaborations/2147483000/deliverables").status_code, 404)

    def test_wrong_role_or_other_owner_gets_403_and_nothing_changes(self):
        did = self.add_deliverable("submitted")
        self.assertEqual(self.post_as(self.creator_id, f"/deliverables/{did}/approve").status_code, 403)
        self.assertEqual(self.post_as(self.other_brand_id, f"/deliverables/{did}/approve").status_code, 403)
        self.assertEqual(self.post_as(self.other_brand_id, f"/deliverables/{did}/revision",
                                      {"feedback": "x"}).status_code, 403)
        self.assertEqual(self.post_as(self.brand_id, f"/deliverables/{did}/submit",
                                      {"content_url": "https://a.example"}).status_code, 403)
        self.assertEqual(self.post_as(self.other_brand_id, f"/collaborations/{self.collaboration_id}/deliverables",
                                      {"title": "X", "due_date": str(self.today)}).status_code, 403)
        self.assertEqual(self.deliverable(did)["status"], "submitted")

    def test_lists_show_only_own_deliverables(self):
        other_campaign = self.create_campaign(self.other_brand_id)
        other_collab = self.create_collaboration(other_campaign, self.other_creator_id)
        self.add_deliverable(title="Mine")
        self.add_deliverable(title="Not mine", collaboration_id=other_collab)
        for user_id in (self.brand_id, self.creator_id):
            html = self.html_as(user_id, "/deliverables")
            self.assertIn("Mine", html)
            self.assertNotIn("Not mine", html)
        self.assertIn("Choose a valid status.", self.html_as(self.brand_id, "/deliverables?status=done"))

    # ── FR-11: define, edit, delete ───────────────────────────────────────────────────────
    def test_brand_defines_a_deliverable(self):
        response = self.post_as(self.brand_id, f"/collaborations/{self.collaboration_id}/deliverables",
                                {"title": "Unboxing video", "description": "2 minutes",
                                 "due_date": str(self.today + timedelta(days=10))})
        self.assertEqual(response.status_code, 302)
        row = sql("SELECT * FROM deliverables WHERE collaboration_id = %s", (self.collaboration_id,))
        self.assertEqual((row["title"], row["status"], row["content_url"]), ("Unboxing video", "pending", None))

    def test_define_form_marks_wrong_fields_and_keeps_the_input(self):
        response = self.post_as(self.brand_id, f"/collaborations/{self.collaboration_id}/deliverables",
                                {"title": "  ", "description": "keep this text",
                                 "due_date": str(self.today - timedelta(days=1))})
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("Enter a title.", html)
        self.assertIn("The due date cannot be in the past", html)
        self.assertIn("keep this text", html)
        self.assertEqual(html.count('aria-invalid="true"'), 2)
        html = self.post_as(self.brand_id, f"/collaborations/{self.collaboration_id}/deliverables",
                            {"title": "x" * 151, "due_date": "31.12.2026"}).get_data(as_text=True)
        self.assertIn("at most 150 characters", html)
        self.assertIn("Enter a valid date", html)
        self.assertIsNone(sql("SELECT 1 FROM deliverables WHERE collaboration_id = %s", (self.collaboration_id,)))

    def test_no_new_deliverable_on_a_completed_collaboration(self):
        self.add_deliverable("approved")                 # a completed collaboration has approved deliverables only
        self.set_collaboration_status("completed")
        self.post_as(self.brand_id, f"/collaborations/{self.collaboration_id}/deliverables",
                     {"title": "Late idea", "due_date": str(self.today + timedelta(days=3))})
        self.assertIsNone(sql("SELECT 1 FROM deliverables WHERE collaboration_id = %s AND title = 'Late idea'",
                              (self.collaboration_id,)))

    def test_edit_only_while_pending_and_due_date_rules(self):
        overdue = self.add_deliverable(due_in_days=-3)
        # keeping the (past) due date while fixing the title is allowed
        self.post_as(self.brand_id, f"/deliverables/{overdue}/edit",
                     {"title": "Fixed title", "due_date": str(self.today - timedelta(days=3))})
        self.assertEqual(self.deliverable(overdue)["title"], "Fixed title")
        # moving it to another past day is not
        html = self.post_as(self.brand_id, f"/deliverables/{overdue}/edit",
                            {"title": "Fixed title", "due_date": str(self.today - timedelta(days=1))}).get_data(as_text=True)
        self.assertIn("cannot be in the past", html)
        # a submitted deliverable cannot be edited any more
        submitted = self.add_deliverable("submitted")
        self.post_as(self.brand_id, f"/deliverables/{submitted}/edit",
                     {"title": "Changed", "due_date": str(self.today + timedelta(days=9))})
        self.assertEqual(self.deliverable(submitted)["title"], "Test video")

    def test_delete_only_before_submission(self):
        pending = self.add_deliverable()
        submitted = self.add_deliverable("submitted")
        self.assertEqual(self.post_as(self.brand_id, f"/deliverables/{pending}/delete").status_code, 302)
        self.assertIsNone(self.deliverable(pending))
        self.post_as(self.brand_id, f"/deliverables/{submitted}/delete")
        self.assertIsNotNone(self.deliverable(submitted))

    # ── FR-11 / FR-12: submit, review, revision history ───────────────────────────────────
    def test_submit_accepts_only_web_links(self):
        did = self.add_deliverable()
        for bad in ("javascript:alert(1)", "data:text/html,<script>alert(1)</script>", "ftp://files.example/x",
                    "https://", "http://exa mple.com/p", "/relative/path", "", "https://x.example/" + "a" * 500):
            html = self.post_as(self.creator_id, f"/deliverables/{did}/submit", {"content_url": bad}).get_data(as_text=True)
            self.assertIn("field-error", html, bad)
            self.assertEqual(self.deliverable(did)["status"], "pending", bad)
        self.post_as(self.creator_id, f"/deliverables/{did}/submit", {"content_url": "https://social.example.com/p/9"})
        row = self.deliverable(did)
        self.assertEqual((row["status"], row["content_url"]), ("submitted", "https://social.example.com/p/9"))
        self.assertIsNotNone(row["submitted_at"])

    def test_unsafe_link_already_in_the_database_is_not_rendered_as_link(self):
        did = self.add_deliverable("submitted", content_url="javascript:alert(document.cookie)")
        html = self.html_as(self.brand_id, f"/deliverables/{did}")
        self.assertNotIn('href="javascript:', html)
        self.assertIn("javascript:alert(document.cookie)", html)   # shown as plain, escaped text

    def test_review_flow_with_revision_history(self):
        did = self.add_deliverable()
        self.post_as(self.creator_id, f"/deliverables/{did}/submit", {"content_url": "https://a.example/1"})
        html = self.post_as(self.brand_id, f"/deliverables/{did}/revision", {"feedback": " "}).get_data(as_text=True)
        self.assertIn("Write what the creator should change.", html)
        self.assertEqual(self.deliverable(did)["status"], "submitted")
        self.post_as(self.brand_id, f"/deliverables/{did}/revision", {"feedback": "Show the logo earlier"})
        self.assertEqual(self.deliverable(did)["status"], "revision_requested")
        self.assertIn("Show the logo earlier", self.html_as(self.creator_id, f"/deliverables/{did}"))
        self.post_as(self.creator_id, f"/deliverables/{did}/submit", {"content_url": "https://a.example/2"})
        self.post_as(self.brand_id, f"/deliverables/{did}/approve")
        row = self.deliverable(did)
        self.assertEqual((row["status"], row["content_url"]), ("approved", "https://a.example/2"))
        # approved is final: neither a second approval nor a revision request changes anything
        self.post_as(self.brand_id, f"/deliverables/{did}/revision", {"feedback": "one more"})
        self.post_as(self.creator_id, f"/deliverables/{did}/submit", {"content_url": "https://a.example/3"})
        self.assertEqual(self.deliverable(did)["status"], "approved")
        self.assertEqual(sql("SELECT count(*) AS n FROM revision_requests WHERE deliverable_id = %s", (did,))["n"], 1)

    def test_nothing_changes_on_a_cancelled_collaboration(self):
        did = self.add_deliverable("submitted")
        self.set_collaboration_status("cancelled")
        self.post_as(self.brand_id, f"/deliverables/{did}/approve")
        self.post_as(self.brand_id, f"/deliverables/{did}/revision", {"feedback": "x"})
        self.assertEqual(self.deliverable(did)["status"], "submitted")

    # ── FR-14: performance metrics ────────────────────────────────────────────────────────
    def metric_form(self, days_ago, views, likes=0, comments=0, clicks=0):
        return {"measured_on": str(self.today - timedelta(days=days_ago)), "views": str(views),
                "likes": str(likes), "comments": str(comments), "clicks": str(clicks)}

    def snapshots(self, did):
        return sql("SELECT measured_on, views FROM performance_metrics WHERE deliverable_id = %s ORDER BY measured_on",
                   (did,), fetch="all")

    def test_metrics_only_for_own_approved_deliverables(self):
        pending = self.add_deliverable()
        self.post_as(self.creator_id, f"/deliverables/{pending}/metrics", self.metric_form(0, 10))
        self.assertEqual(self.snapshots(pending), [])
        approved = self.add_deliverable("approved")
        self.assertEqual(self.post_as(self.brand_id, f"/deliverables/{approved}/metrics",
                                      self.metric_form(0, 10)).status_code, 403)
        self.assertEqual(self.post_as(self.other_creator_id, f"/deliverables/{approved}/metrics",
                                      self.metric_form(0, 10)).status_code, 403)
        self.assertEqual(self.snapshots(approved), [])

    def test_metric_rules_with_messages_next_to_the_field(self):
        did = self.add_deliverable("approved", approved_days_ago=5)
        self.assertEqual(self.post_as(self.creator_id, f"/deliverables/{did}/metrics",
                                      self.metric_form(3, 1000, 50, 5, 20)).status_code, 302)
        cases = [
            (self.metric_form(3, 1100), "There is already a snapshot"),            # same day
            (self.metric_form(9, 10), "between the approval day"),                  # before approval
            (self.metric_form(-1, 2000), "between the approval day"),               # tomorrow
            (self.metric_form(1, 900, 60, 6, 25), "Must be at least 1,000"),        # views went down
            (self.metric_form(4, 2000), "Must be at most 1,000"),                   # above the later day
            (self.metric_form(1, "1.200"), "digits only"),
            (self.metric_form(1, -5), "digits only"),
            ({**self.metric_form(1, 5000), "likes": str(2_147_483_648)}, "2,147,483,647"),
        ]
        for form, message in cases:
            response = self.post_as(self.creator_id, f"/deliverables/{did}/metrics", form)
            html = response.get_data(as_text=True)
            self.assertEqual(response.status_code, 200, message)
            self.assertIn(message, html)
            self.assertIn('aria-invalid="true"', html)
            self.assertIn(f'value="{form["views"]}"', html)                    # the input is kept
        self.assertEqual([s["views"] for s in self.snapshots(did)], [1000])
        # a correct later snapshot is stored; views above the INTEGER range fit (BIGINT)
        self.post_as(self.creator_id, f"/deliverables/{did}/metrics", self.metric_form(1, 5_000_000_000, 60, 6, 25))
        self.assertEqual([s["views"] for s in self.snapshots(did)], [1000, 5_000_000_000])

    def test_metric_update_and_delete_keep_order_and_freeze_after_completion(self):
        did = self.add_deliverable("approved", approved_days_ago=6)
        first = self.add_snapshot(did, 4, 1000)
        self.add_snapshot(did, 2, 3000)
        html = self.post_as(self.creator_id, f"/metrics/{first}/edit",
                            {"views": "3500", "likes": "0", "comments": "0", "clicks": "0"}).get_data(as_text=True)
        self.assertIn("Must be at most 3,000", html)
        self.post_as(self.creator_id, f"/metrics/{first}/edit", {"views": "2500", "likes": "0", "comments": "0", "clicks": "0"})
        self.assertEqual([s["views"] for s in self.snapshots(did)], [2500, 3000])
        self.assertEqual(self.post_as(self.brand_id, f"/metrics/{first}/edit", {"views": "1"}).status_code, 403)
        self.assertEqual(self.get_as(self.other_creator_id, f"/metrics/{first}/edit").status_code, 403)
        # after the brand completes the collaboration the recorded numbers are final ...
        self.set_collaboration_status("completed")
        self.assertEqual(self.get_as(self.creator_id, f"/metrics/{first}/edit").status_code, 302)
        self.post_as(self.creator_id, f"/metrics/{first}/edit", {"views": "2600", "likes": "0", "comments": "0", "clicks": "0"})
        self.post_as(self.creator_id, f"/metrics/{first}/delete")
        self.assertEqual([s["views"] for s in self.snapshots(did)], [2500, 3000])
        # ... but a newer snapshot can still be added
        self.post_as(self.creator_id, f"/deliverables/{did}/metrics", self.metric_form(0, 4000))
        self.assertEqual([s["views"] for s in self.snapshots(did)], [2500, 3000, 4000])

    def test_creator_deletes_a_snapshot_while_active(self):
        did = self.add_deliverable("approved")
        metric = self.add_snapshot(did, 1, 700)
        self.assertEqual(self.post_as(self.other_creator_id, f"/metrics/{metric}/delete").status_code, 403)
        self.post_as(self.creator_id, f"/metrics/{metric}/delete")
        self.assertEqual(self.snapshots(did), [])

    # ── Q-07 and Q-06 ─────────────────────────────────────────────────────────────────────
    def test_q07_overdue_report(self):
        self.add_deliverable(due_in_days=-4, title="Late reel")
        self.add_deliverable("revision_requested", due_in_days=-2, title="Late story")
        self.add_deliverable("submitted", due_in_days=-6, title="Waiting for review")
        self.add_deliverable(due_in_days=3, title="Not due yet")
        other_campaign = self.create_campaign(self.other_brand_id)
        self.add_deliverable(due_in_days=-9, title="Other brand late",
                             collaboration_id=self.create_collaboration(other_campaign, self.other_creator_id))
        html = self.html_as(self.brand_id, "/reports/overdue-deliverables")
        self.assertIn("Late reel", html)
        self.assertIn("Late story", html)
        self.assertLess(html.index("Late reel"), html.index("Late story"))     # most days overdue first
        self.assertIn("2 overdue deliverable(s)", html)
        self.assertIn("1 submission(s)", html)
        for title in ("Waiting for review", "Not due yet", "Other brand late"):
            self.assertNotIn(title, html)
        self.assertEqual(self.get_as(self.creator_id, "/reports/overdue-deliverables").status_code, 403)
        self.assertIn("Late reel", self.html_as(self.admin_id, f"/reports/overdue-deliverables?brand_id={self.brand_id}"))
        self.assertEqual(self.get_as(self.brand_id, "/reports/overdue-deliverables?brand_id=1").status_code, 200)

    def test_q06_lists_creators_above_the_campaign_rate(self):
        # rates: A 20 % on 100 views, B 6 % on 10,000 views, C 4 % on 10,000 views
        # campaign rate = 1,020 / 20,100 = 5.07 % -> A and B are above, C is not
        # (the plain average of the three rates, 10 %, would have listed only A)
        b = self.create_creator("Creator B")
        c = self.create_creator("Creator C")
        for creator_id, views, interactions in ((self.creator_id, 100, 20), (b, 10_000, 600), (c, 10_000, 400)):
            collab = (self.collaboration_id if creator_id == self.creator_id
                      else self.create_collaboration(self.campaign_id, creator_id))
            did = self.add_deliverable("approved", collaboration_id=collab)
            self.add_snapshot(did, 3, views // 2, interactions // 4)             # older snapshot: ignored
            self.add_snapshot(did, 1, views, interactions, 0, 10)                # latest snapshot: used
        html = self.html_as(self.brand_id, f"/reports/top-creators?campaign_id={self.campaign_id}")
        self.assertIn("5.07 %", html)
        self.assertIn("Deliverables Test Creator", html)
        self.assertIn("Creator B", html)
        self.assertNotIn("Creator C", html)
        self.assertIn("2 creator(s) above", html)
        self.assertEqual(self.get_as(self.other_brand_id, f"/reports/top-creators?campaign_id={self.campaign_id}").status_code, 403)
        self.assertEqual(self.get_as(self.creator_id, f"/reports/top-creators?campaign_id={self.campaign_id}").status_code, 403)
        self.assertEqual(self.get_as(self.brand_id, "/reports/top-creators?campaign_id=2147483000").status_code, 404)
        self.assertIn("Creator B", self.html_as(self.admin_id, f"/reports/top-creators?campaign_id={self.campaign_id}"))

    def test_q06_explains_a_campaign_with_one_measured_creator(self):
        did = self.add_deliverable("approved")
        self.add_snapshot(did, 1, 1000, 80)
        html = self.html_as(self.brand_id, f"/reports/top-creators?campaign_id={self.campaign_id}")
        self.assertIn("Only one creator has metrics", html)

    # ── NFR-06: 20 rows per page ──────────────────────────────────────────────────────────
    def test_lists_show_20_rows_per_page(self):
        for i in range(25):
            self.add_deliverable(due_in_days=i + 1, title=f"Paged item {i:02d}")
        page1 = self.html_as(self.creator_id, "/deliverables")
        page2 = self.html_as(self.creator_id, "/deliverables?page=2")
        self.assertEqual(len(re.findall(r"Paged item \d\d", page1)), 20)
        self.assertEqual(len(re.findall(r"Paged item \d\d", page2)), 5)
        self.assertIn("page=2", page1)
        self.assertNotIn("page=3", page2)
        collab = self.html_as(self.brand_id, f"/collaborations/{self.collaboration_id}/deliverables")
        self.assertEqual(len(re.findall(r"Paged item \d\d", collab)), 20)
        self.assertEqual(self.get_as(self.creator_id, "/deliverables?page=99999999999999999999").status_code, 200)

    def test_deliverable_page_pages_metrics_and_revision_history(self):
        approved = self.add_deliverable("approved", approved_days_ago=30)
        for days_ago in range(25, 0, -1):                       # 25 daily snapshots, growing totals
            self.add_snapshot(approved, days_ago, 1000 + (25 - days_ago) * 10)
        rows = r"<td>\d{4}-\d\d-\d\d</td>\s*<td class=\"num\">"
        page1 = self.html_as(self.creator_id, f"/deliverables/{approved}")
        page2 = self.html_as(self.creator_id, f"/deliverables/{approved}?mpage=2")
        self.assertEqual(len(re.findall(rows, page1)), 20)
        self.assertEqual(len(re.findall(rows, page2)), 5)
        self.assertLess(page1.index("1,240"), page1.index("1,050"))   # newest snapshot first
        self.assertIn("25 snapshots", page1)
        self.assertIn("mpage=2", page1)

        returned = self.add_deliverable("revision_requested")
        for i in range(23):
            sql("""INSERT INTO revision_requests (deliverable_id, feedback, requested_at)
                   VALUES (%s, %s, now() - make_interval(hours => %s))""", (returned, f"Feedback round {i + 1:02d}", 23 - i))
        page1 = self.html_as(self.creator_id, f"/deliverables/{returned}")
        page2 = self.html_as(self.creator_id, f"/deliverables/{returned}?rpage=2")
        self.assertEqual(len(re.findall(r"<td>Feedback round \d\d</td>", page1)), 20)
        self.assertEqual(len(re.findall(r"<td>Feedback round \d\d</td>", page2)), 3)
        self.assertIn("<td>Feedback round 01</td>", page2)               # oldest round on the last page
        # the creator always sees the latest request above the submit form, on every page
        for html in (page1, page2):
            self.assertIn("<strong>Requested change:</strong> Feedback round 23", html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
