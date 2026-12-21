"""Flask tests for applications and invitations (owner: Erdem Hasbek).
FR-06, FR-07, FR-08, FR-09, NFR-05 (one-transaction acceptance), NFR-02 checks, budget cap, Q-04 page.

Run against a dedicated, empty test database that was initialised with schema.sql:
    createdb teamsql_test
    psql -d teamsql_test -f schema.sql
    TEST_DATABASE_URL=postgresql://postgres@localhost:5432/teamsql_test python db/tests/test_matching_flask.py

Each test creates its own rows (e-mails ending in @example.invalid) and deletes them afterwards.
Logging in writes user_id + csrf_token into the session, like the other members' Flask tests.
"""
import os
import sys
import unittest
import uuid
from datetime import date, timedelta
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[2]
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "postgresql:///teamsql_test")
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ.setdefault("SECRET_KEY", "matching-flask-test-secret-key")
sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402


def sql(query, params=None, fetch="one"):
    with psycopg.connect(TEST_DATABASE_URL, row_factory=dict_row, autocommit=True) as conn:
        cur = conn.execute(query, params)
        if fetch == "one":
            return cur.fetchone() if cur.description else None
        return cur.fetchall()


class MatchingFixtures:
    """Test data helpers shared with db/tests/matching_concurrency_test.py."""

    def make_fixtures(self):
        self.user_ids, self.niche_ids, self.campaign_ids = [], [], []
        self.niche_id = self.create_niche()
        self.brand_id = self.create_brand("Matching Test Brand")
        self.other_brand_id = self.create_brand("Other Matching Brand")
        self.creator_id = self.create_creator("Matching Test Creator")
        self.other_creator_id = self.create_creator("Other Matching Creator")
        self.admin_id = self.create_user("admin")
        self.campaign_id = self.create_campaign(self.brand_id, budget=5000)

    def drop_fixtures(self):
        with psycopg.connect(TEST_DATABASE_URL) as conn:          # one transaction, FK order
            conn.execute("SET session_replication_role = replica")   # cleanup: skip the guard triggers of schema.sql
            conn.execute("DELETE FROM collaborations WHERE campaign_id = ANY(%s)", (self.campaign_ids,))
            conn.execute("DELETE FROM applications WHERE campaign_id = ANY(%s)", (self.campaign_ids,))
            conn.execute("DELETE FROM invitations WHERE campaign_id = ANY(%s)", (self.campaign_ids,))
            conn.execute("DELETE FROM campaigns WHERE campaign_id = ANY(%s)", (self.campaign_ids,))
            conn.execute("DELETE FROM creators WHERE creator_id = ANY(%s)", (self.user_ids,))
            conn.execute("DELETE FROM brands WHERE brand_id = ANY(%s)", (self.user_ids,))
            conn.execute("DELETE FROM users WHERE user_id = ANY(%s)", (self.user_ids,))
            conn.execute("DELETE FROM niches WHERE niche_id = ANY(%s)", (self.niche_ids,))

    def create_user(self, role, status="active"):
        user_id = sql("INSERT INTO users (email, password_hash, role, status) VALUES (%s, %s, %s, %s) RETURNING user_id",
                      (f"erdem-{uuid.uuid4().hex}@example.invalid", "test-only-not-a-login-hash", role, status))["user_id"]
        self.user_ids.append(user_id)
        return user_id

    def create_niche(self):
        niche_id = sql("INSERT INTO niches (name) VALUES (%s) RETURNING niche_id",
                       (f"Matching test {uuid.uuid4().hex[:12]}",))["niche_id"]
        self.niche_ids.append(niche_id)
        return niche_id

    def create_brand(self, name, status="active"):
        brand_id = self.create_user("brand", status)
        sql("INSERT INTO brands (brand_id, company_name, industry) VALUES (%s, %s, 'Testing')",
            (brand_id, f"{name} {uuid.uuid4().hex[:6]}"))
        return brand_id

    def create_creator(self, name, status="active", profile=True):
        creator_id = self.create_user("creator", status)
        if profile:
            sql("INSERT INTO creators (creator_id, display_name, main_platform) VALUES (%s, %s, 'youtube')",
                (creator_id, name))
        return creator_id

    def create_campaign(self, brand_id, budget=5000, status="open", ends_in_days=30):
        campaign_id = sql(
            """INSERT INTO campaigns (brand_id, niche_id, title, requirements, budget, start_date, end_date, status)
               VALUES (%s, %s, 'Matching test campaign', 'Test', %s, %s, %s, %s) RETURNING campaign_id""",
            (brand_id, self.niche_id, budget, date.today() - timedelta(days=60),
             date.today() + timedelta(days=ends_in_days), status))["campaign_id"]
        self.campaign_ids.append(campaign_id)
        return campaign_id

    def create_application(self, creator_id, fee=1000, campaign_id=None, status="pending"):
        return sql("""INSERT INTO applications (campaign_id, creator_id, proposed_fee, status, resolved_at)
                      VALUES (%s, %s, %s, %s, CASE WHEN %s = 'pending' THEN NULL ELSE now() END)
                      RETURNING application_id""",
                   (campaign_id or self.campaign_id, creator_id, fee, status, status))["application_id"]

    def create_invitation(self, creator_id, fee=1000, campaign_id=None, status="pending"):
        return sql("""INSERT INTO invitations (campaign_id, creator_id, offered_fee, status, resolved_at)
                      VALUES (%s, %s, %s, %s, CASE WHEN %s = 'pending' THEN NULL ELSE now() END)
                      RETURNING invitation_id""",
                   (campaign_id or self.campaign_id, creator_id, fee, status, status))["invitation_id"]


class MatchingFlaskTests(MatchingFixtures, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        name = sql("SELECT current_database() AS name")["name"]
        if "test" not in name.lower():
            raise RuntimeError("These tests must use a dedicated test database (its name must contain 'test').")
        cls.app = create_app()
        cls.app.config.update(TESTING=True)

    def setUp(self):
        self.client = self.app.test_client()
        self.make_fixtures()

    def tearDown(self):
        self.drop_fixtures()

    # ── helpers ──────────────────────────────────────────────────────────────────────────
    def login(self, user_id):
        with self.client.session_transaction() as session:
            session["user_id"] = user_id
            session["csrf_token"] = "test-token"

    def post_as(self, user_id, path, data=None):
        self.login(user_id)
        self.last = self.client.post(path, data={"csrf_token": "test-token", **(data or {})})
        return self.last

    def get_as(self, user_id, path):
        self.login(user_id)
        self.last = self.client.get(path)
        return self.last

    def flashes(self):
        """Messages of the last request: flashed for the next page (after a redirect), or already
        shown on the page that was rendered again (a refused form keeps the user's input)."""
        with self.client.session_transaction() as session:
            pending = " ".join(message for _, message in session.get("_flashes", []))
        return pending + " " + self.last.get_data(as_text=True)

    def application(self, application_id):
        return sql("SELECT status, proposed_fee, resolved_at FROM applications WHERE application_id = %s",
                   (application_id,))

    def invitation(self, invitation_id):
        return sql("SELECT status, offered_fee FROM invitations WHERE invitation_id = %s", (invitation_id,))

    def collaborations(self, campaign_id=None):
        return sql("""SELECT collaboration_id, creator_id, application_id, invitation_id, agreed_fee, status
                      FROM collaborations WHERE campaign_id = %s ORDER BY collaboration_id""",
                   (campaign_id or self.campaign_id,), fetch="all")

    def applications_of(self, creator_id, campaign_id=None):
        return sql("SELECT application_id, status FROM applications WHERE campaign_id = %s AND creator_id = %s",
                   (campaign_id or self.campaign_id, creator_id), fetch="all")

    # ── NFR-02: who may open what ─────────────────────────────────────────────────────────
    def test_guest_is_sent_to_login_and_wrong_roles_get_403(self):
        for path in ("/my/applications", "/my/invitations", "/brands/invitations", "/brands/funnel",
                     f"/campaigns/{self.campaign_id}/apply"):
            self.assertIn(self.client.get(path).status_code, (302, 401), path)
        self.assertEqual(self.get_as(self.brand_id, "/my/applications").status_code, 403)
        self.assertEqual(self.get_as(self.creator_id, "/brands/funnel").status_code, 403)
        self.assertEqual(self.get_as(self.admin_id, "/my/invitations").status_code, 403)
        self.assertEqual(self.get_as(self.admin_id, f"/brands/campaigns/{self.campaign_id}/applications").status_code, 403)

    def test_other_brand_cannot_see_or_answer_applications(self):
        application_id = self.create_application(self.creator_id)
        self.assertEqual(self.get_as(self.other_brand_id, f"/brands/campaigns/{self.campaign_id}/applications").status_code, 403)
        self.assertEqual(self.post_as(self.other_brand_id, f"/applications/{application_id}/accept",
                                      {"seen_fee": "1000"}).status_code, 403)
        self.assertEqual(self.post_as(self.other_brand_id, f"/applications/{application_id}/reject").status_code, 403)
        self.assertEqual(self.application(application_id)["status"], "pending")
        self.assertEqual(self.get_as(self.brand_id, "/brands/campaigns/2147483000/applications").status_code, 404)

    def test_other_creator_cannot_touch_an_application_or_invitation(self):
        application_id = self.create_application(self.creator_id)
        invitation_id = self.create_invitation(self.creator_id)
        for path in (f"/applications/{application_id}/withdraw", f"/applications/{application_id}/delete",
                     f"/applications/{application_id}/edit", f"/invitations/{invitation_id}/decline",
                     f"/invitations/{invitation_id}/accept"):
            self.assertEqual(self.post_as(self.other_creator_id, path, {"fee": "1", "seen_fee": "1000"}).status_code,
                             403, path)
        self.assertEqual(self.application(application_id)["status"], "pending")
        self.assertEqual(self.invitation(invitation_id)["status"], "pending")

    # ── FR-06: applying ───────────────────────────────────────────────────────────────────
    def test_creator_applies_once(self):
        response = self.post_as(self.creator_id, f"/campaigns/{self.campaign_id}/apply",
                                {"fee": "1500,50", "cover_note": "Weekly videos"})
        self.assertEqual(response.status_code, 302)
        (row,) = self.applications_of(self.creator_id)
        self.assertEqual(row["status"], "pending")
        self.assertEqual(str(self.application(row["application_id"])["proposed_fee"]), "1500.50")
        self.post_as(self.creator_id, f"/campaigns/{self.campaign_id}/apply", {"fee": "900"})
        self.assertIn("already applied", self.flashes())
        self.assertEqual(len(self.applications_of(self.creator_id)), 1)

    def test_apply_is_refused_for_closed_ended_or_suspended_campaigns(self):
        closed = self.create_campaign(self.brand_id, status="closed")
        ended = self.create_campaign(self.brand_id, ends_in_days=-1)
        suspended_brand = self.create_brand("Suspended brand", status="suspended")
        of_suspended = self.create_campaign(suspended_brand)
        for campaign_id, reason in ((closed, "This campaign is closed."), (ended, "This campaign has already ended."),
                                   (of_suspended, "brand account is suspended.")):
            self.post_as(self.creator_id, f"/campaigns/{campaign_id}/apply", {"fee": "500"})
            self.assertIn(reason, self.flashes())
            self.assertEqual(self.applications_of(self.creator_id, campaign_id), [])

    def test_apply_needs_a_profile_a_valid_fee_and_a_fee_within_budget(self):
        no_profile = self.create_creator("No profile", profile=False)
        self.post_as(no_profile, f"/campaigns/{self.campaign_id}/apply", {"fee": "500"})
        self.assertIn("profile first", self.flashes())
        for fee, message in (("abc", "positive amount"), ("-5", "positive amount"), ("10.555", "positive amount"),
                             ("5000.01", "higher than the campaign budget")):
            html = self.post_as(self.creator_id, f"/campaigns/{self.campaign_id}/apply",
                                {"fee": fee}).get_data(as_text=True)
            self.assertIn(message, html, fee)
            self.assertIn('value="' + fee + '"', html)                          # the input is kept (NFR-06)
        html = self.post_as(self.creator_id, f"/campaigns/{self.campaign_id}/apply",
                            {"fee": "100", "cover_note": "x" * 1001}).get_data(as_text=True)
        self.assertIn("At most 1000 characters", html)
        self.assertEqual(self.applications_of(self.creator_id), [])

    def test_apply_is_refused_when_the_pair_has_a_collaboration(self):
        invitation_id = self.create_invitation(self.creator_id, status="accepted")
        sql("""INSERT INTO collaborations (campaign_id, creator_id, invitation_id, agreed_fee)
               VALUES (%s, %s, %s, 1000)""", (self.campaign_id, self.creator_id, invitation_id))
        self.post_as(self.creator_id, f"/campaigns/{self.campaign_id}/apply", {"fee": "500"})
        self.assertIn("already have a collaboration", self.flashes())
        self.assertEqual(self.applications_of(self.creator_id), [])

    def test_edit_only_while_pending(self):
        application_id = self.create_application(self.creator_id, fee=1000)
        self.post_as(self.creator_id, f"/applications/{application_id}/edit", {"fee": "1200", "cover_note": "new"})
        self.assertEqual(str(self.application(application_id)["proposed_fee"]), "1200.00")
        sql("UPDATE applications SET status = 'rejected', resolved_at = now() WHERE application_id = %s",
            (application_id,))
        self.post_as(self.creator_id, f"/applications/{application_id}/edit", {"fee": "1300"})
        self.assertIn("no longer pending", self.flashes())
        self.assertEqual(str(self.application(application_id)["proposed_fee"]), "1200.00")

    def test_withdraw_keeps_history_and_blocks_a_new_application(self):
        application_id = self.create_application(self.creator_id)
        self.post_as(self.creator_id, f"/applications/{application_id}/withdraw")
        row = self.application(application_id)
        self.assertEqual(row["status"], "withdrawn")
        self.assertIsNotNone(row["resolved_at"])
        self.post_as(self.creator_id, f"/campaigns/{self.campaign_id}/apply", {"fee": "500"})
        self.assertIn("cannot apply again", self.flashes())
        self.post_as(self.creator_id, f"/applications/{application_id}/withdraw")
        self.assertIn("no longer pending", self.flashes())

    def test_delete_removes_the_application_and_allows_a_new_one(self):
        application_id = self.create_application(self.creator_id)
        self.post_as(self.creator_id, f"/applications/{application_id}/delete")
        self.assertIsNone(self.application(application_id))
        self.post_as(self.creator_id, f"/campaigns/{self.campaign_id}/apply", {"fee": "700"})
        self.assertEqual([r["status"] for r in self.applications_of(self.creator_id)], ["pending"])
        rejected = self.create_application(self.other_creator_id, status="rejected")
        self.post_as(self.other_creator_id, f"/applications/{rejected}/delete")
        self.assertIsNotNone(self.application(rejected))                    # only pending can be deleted

    # ── FR-07 + NFR-05: accepting an application ─────────────────────────────────────────
    def test_accept_creates_one_collaboration_and_cancels_the_pending_invitation(self):
        application_id = self.create_application(self.creator_id, fee=1200)
        invitation_id = self.create_invitation(self.creator_id, fee=1100)
        response = self.post_as(self.brand_id, f"/applications/{application_id}/accept", {"seen_fee": "1200.00"})
        self.assertEqual(response.status_code, 302)
        (co,) = self.collaborations()
        self.assertEqual((co["application_id"], co["invitation_id"], str(co["agreed_fee"]), co["status"]),
                         (application_id, None, "1200.00", "active"))
        self.assertIn(f"/collaborations/{co['collaboration_id']}", response.headers["Location"])
        self.assertEqual(self.application(application_id)["status"], "accepted")
        self.assertEqual(self.invitation(invitation_id)["status"], "cancelled")
        self.post_as(self.brand_id, f"/applications/{application_id}/accept", {"seen_fee": "1200"})   # double click
        self.assertIn("no longer pending", self.flashes())
        self.assertEqual(len(self.collaborations()), 1)

    def test_accept_is_refused_when_the_fee_changed_after_the_page_was_loaded(self):
        application_id = self.create_application(self.creator_id, fee=1000)
        sql("UPDATE applications SET proposed_fee = 4000 WHERE application_id = %s", (application_id,))
        self.post_as(self.brand_id, f"/applications/{application_id}/accept", {"seen_fee": "1000"})
        self.assertIn("changed the proposed fee to 4000", self.flashes())
        self.assertEqual(self.application(application_id)["status"], "pending")
        self.assertEqual(self.collaborations(), [])

    def test_budget_cap_refuses_an_accept_that_would_exceed_the_budget(self):
        first = self.create_application(self.creator_id, fee=3000)
        second = self.create_application(self.other_creator_id, fee=2500)
        self.post_as(self.brand_id, f"/applications/{first}/accept", {"seen_fee": "3000"})
        self.post_as(self.brand_id, f"/applications/{second}/accept", {"seen_fee": "2500"})
        self.assertIn("exceed the campaign budget", self.flashes())
        self.assertIn("at most 2000.00", self.flashes())
        self.assertEqual(self.application(second)["status"], "pending")
        self.assertEqual(len(self.collaborations()), 1)
        sql("UPDATE collaborations SET status = 'cancelled', ended_at = now() WHERE campaign_id = %s",
            (self.campaign_id,))                                                  # cancelled fees free the budget
        self.post_as(self.brand_id, f"/applications/{second}/accept", {"seen_fee": "2500"})
        self.assertEqual(self.application(second)["status"], "accepted")

    def test_accept_is_refused_for_suspended_creators_and_closed_campaigns(self):
        suspended = self.create_creator("Suspended creator", status="suspended")
        application_id = self.create_application(suspended)
        self.post_as(self.brand_id, f"/applications/{application_id}/accept", {"seen_fee": "1000"})
        self.assertIn("account is suspended.", self.flashes())
        other = self.create_application(self.creator_id)
        # closing cancels the pending requests (a closed campaign keeps none: trg_guard_closed_campaign)
        sql("UPDATE applications SET status = 'cancelled', resolved_at = now() WHERE campaign_id = %s "
            "AND status = 'pending'", (self.campaign_id,))
        sql("UPDATE campaigns SET status = 'closed' WHERE campaign_id = %s", (self.campaign_id,))
        self.post_as(self.brand_id, f"/applications/{other}/accept", {"seen_fee": "1000"})
        self.assertIn("no longer pending (it is cancelled)", self.flashes())
        self.assertEqual(self.collaborations(), [])

    def test_nfr05_a_failure_inside_the_accept_rolls_everything_back(self):
        # The pair already has a collaboration (from an accepted invitation), and a stray pending application.
        # Step 3 (guarded update) succeeds, step 4 (insert) hits UNIQUE(campaign_id, creator_id):
        # the application must stay pending and no second collaboration may appear.
        application_id = self.create_application(self.creator_id, fee=1000)   # sent before the collaboration
        invitation_id = self.create_invitation(self.creator_id, status="accepted")
        sql("""INSERT INTO collaborations (campaign_id, creator_id, invitation_id, agreed_fee)
               VALUES (%s, %s, %s, 1000)""", (self.campaign_id, self.creator_id, invitation_id))
        self.post_as(self.brand_id, f"/applications/{application_id}/accept", {"seen_fee": "1000"})
        self.assertIn("already has a collaboration", self.flashes())
        self.assertEqual(self.application(application_id)["status"], "pending")
        self.assertIsNone(self.application(application_id)["resolved_at"])
        self.assertEqual(len(self.collaborations()), 1)

    def test_reject(self):
        application_id = self.create_application(self.creator_id)
        self.post_as(self.brand_id, f"/applications/{application_id}/reject")
        self.assertEqual(self.application(application_id)["status"], "rejected")
        self.post_as(self.brand_id, f"/applications/{application_id}/accept", {"seen_fee": "1000"})
        self.assertIn("no longer pending", self.flashes())
        self.assertEqual(self.collaborations(), [])

    # ── FR-08: inviting ───────────────────────────────────────────────────────────────────
    def test_brand_invites_edits_and_deletes(self):
        path = f"/brands/campaigns/{self.campaign_id}/invite/{self.creator_id}"
        self.assertEqual(self.post_as(self.brand_id, path, {"fee": "900", "message": "Hi"}).status_code, 302)
        invitation_id = sql("SELECT invitation_id FROM invitations WHERE campaign_id = %s AND creator_id = %s",
                            (self.campaign_id, self.creator_id))["invitation_id"]
        self.post_as(self.brand_id, path, {"fee": "950"})
        self.assertIn("already invited", self.flashes())
        self.post_as(self.brand_id, f"/invitations/{invitation_id}/edit", {"fee": "1100", "message": "Raised"})
        self.assertEqual(str(self.invitation(invitation_id)["offered_fee"]), "1100.00")
        self.post_as(self.brand_id, f"/invitations/{invitation_id}/delete")
        self.assertIsNone(self.invitation(invitation_id))

    def test_invite_rules(self):
        self.assertEqual(self.get_as(self.other_brand_id,
                                     f"/brands/campaigns/{self.campaign_id}/invite/{self.creator_id}").status_code, 403)
        self.assertEqual(self.get_as(self.brand_id,
                                     f"/brands/campaigns/{self.campaign_id}/invite/2147483000").status_code, 404)
        suspended = self.create_creator("Suspended creator", status="suspended")
        self.post_as(self.brand_id, f"/brands/campaigns/{self.campaign_id}/invite/{suspended}", {"fee": "500"})
        self.assertIn("account is suspended.", self.flashes())
        declined = self.create_invitation(self.other_creator_id, status="declined")
        self.post_as(self.brand_id, f"/brands/campaigns/{self.campaign_id}/invite/{self.other_creator_id}",
                     {"fee": "500"})
        self.assertIn("cannot invite this creator again", self.flashes())
        closed = self.create_campaign(self.brand_id, status="closed")
        self.post_as(self.brand_id, f"/brands/campaigns/{closed}/invite/{self.creator_id}", {"fee": "500"})
        self.assertIn("This campaign is closed.", self.flashes())
        html = self.post_as(self.brand_id, f"/brands/campaigns/{self.campaign_id}/invite/{self.creator_id}",
                            {"fee": "9999"}).get_data(as_text=True)
        self.assertIn("higher than the campaign budget", html)
        self.assertEqual(sql("SELECT count(*) AS n FROM invitations WHERE campaign_id = ANY(%s) AND invitation_id <> %s",
                             (self.campaign_ids, declined))["n"], 0)

    def test_other_brand_cannot_edit_or_delete_an_invitation(self):
        invitation_id = self.create_invitation(self.creator_id)
        self.assertEqual(self.post_as(self.other_brand_id, f"/invitations/{invitation_id}/edit",
                                      {"fee": "1"}).status_code, 403)
        self.assertEqual(self.post_as(self.other_brand_id, f"/invitations/{invitation_id}/delete").status_code, 403)
        self.assertEqual(str(self.invitation(invitation_id)["offered_fee"]), "1000.00")

    # ── FR-09: answering an invitation ───────────────────────────────────────────────────
    def test_creator_accepts_an_invitation_and_the_pending_application_is_cancelled(self):
        invitation_id = self.create_invitation(self.creator_id, fee=1500)
        application_id = self.create_application(self.creator_id, fee=1800)
        response = self.post_as(self.creator_id, f"/invitations/{invitation_id}/accept", {"seen_fee": "1500"})
        self.assertEqual(response.status_code, 302)
        (co,) = self.collaborations()
        self.assertEqual((co["invitation_id"], co["application_id"], str(co["agreed_fee"])),
                         (invitation_id, None, "1500.00"))
        self.assertEqual(self.invitation(invitation_id)["status"], "accepted")
        self.assertEqual(self.application(application_id)["status"], "cancelled")

    def test_accepting_an_invitation_checks_fee_and_budget(self):
        invitation_id = self.create_invitation(self.creator_id, fee=1500)
        self.post_as(self.creator_id, f"/invitations/{invitation_id}/accept", {"seen_fee": "1400"})
        self.assertIn("changed the offered fee", self.flashes())
        other = self.create_application(self.other_creator_id, fee=4000)
        self.post_as(self.brand_id, f"/applications/{other}/accept", {"seen_fee": "4000"})
        self.post_as(self.creator_id, f"/invitations/{invitation_id}/accept", {"seen_fee": "1500"})
        self.assertIn("exceed the campaign budget", self.flashes())
        self.assertEqual(self.invitation(invitation_id)["status"], "pending")

    def test_decline(self):
        invitation_id = self.create_invitation(self.creator_id)
        self.post_as(self.creator_id, f"/invitations/{invitation_id}/decline")
        self.assertEqual(self.invitation(invitation_id)["status"], "declined")
        self.post_as(self.creator_id, f"/invitations/{invitation_id}/accept", {"seen_fee": "1000"})
        self.assertIn("no longer pending", self.flashes())
        self.assertEqual(self.collaborations(), [])

    # ── lists and Q-04 ────────────────────────────────────────────────────────────────────
    def test_lists_show_only_own_rows(self):
        mine = self.create_application(self.creator_id)
        other_campaign = self.create_campaign(self.other_brand_id)
        self.create_application(self.other_creator_id, campaign_id=other_campaign)
        self.create_invitation(self.other_creator_id, campaign_id=other_campaign)
        html = self.get_as(self.creator_id, "/my/applications").get_data(as_text=True)
        self.assertIn(f"<td>{mine}</td>", html)
        self.assertEqual(self.get_as(self.creator_id, "/my/invitations").get_data(as_text=True).count("<tr class="), 0)
        html = self.get_as(self.brand_id, "/brands/invitations").get_data(as_text=True)
        self.assertIn("No invitations found.", html)
        self.assertIn("Choose a valid status.",
                      self.get_as(self.creator_id, "/my/applications?status=everything").get_data(as_text=True))

    def test_lists_have_20_rows_per_page(self):
        for _ in range(21):
            self.create_application(self.create_creator("Paged creator"), fee=10)
        page1 = self.get_as(self.brand_id, f"/brands/campaigns/{self.campaign_id}/applications").get_data(as_text=True)
        page2 = self.get_as(self.brand_id,
                            f"/brands/campaigns/{self.campaign_id}/applications?page=2").get_data(as_text=True)
        self.assertEqual(page1.count('<tr class="pending">'), 20)
        self.assertEqual(page2.count('<tr class="pending">'), 1)
        self.assertIn("Next", page1)

    def test_q04_funnel_counts_requests_of_own_campaigns(self):
        a1 = self.create_application(self.creator_id, fee=1000)
        self.create_application(self.other_creator_id, fee=2000, status="rejected")
        self.create_invitation(self.create_creator("Third"), fee=1500, status="declined")
        self.post_as(self.brand_id, f"/applications/{a1}/accept", {"seen_fee": "1000"})
        other_campaign = self.create_campaign(self.other_brand_id)
        self.create_application(self.creator_id, campaign_id=other_campaign)
        html = self.get_as(self.brand_id, "/brands/funnel").get_data(as_text=True)
        self.assertIn(f"/brands/campaigns/{self.campaign_id}/applications", html)
        self.assertNotIn(f"/brands/campaigns/{other_campaign}/applications", html)
        self.assertIn('<td class="num">33.3</td>', html)       # 1 accepted / (1 + 1 rejected + 1 declined)
        self.assertIn('<td class="num">1500.00</td>', html)    # average proposed fee (1000 + 2000) / 2


if __name__ == "__main__":
    unittest.main(verbosity=1)
