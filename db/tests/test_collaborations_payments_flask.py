"""Flask tests for collaborations, payments and the campaign report (owner: Emir Selim İslam).
FR-10, FR-13, FR-15, NFR-02 checks of these routes, NFR-08 business rule, shared-skeleton error pages.

Run against a dedicated, empty test database that was initialised with schema.sql:
    createdb teamsql_emir_test
    psql -d teamsql_emir_test -f schema.sql
    set TEST_DATABASE_URL=postgresql://postgres:PASSWORD@localhost:5432/teamsql_emir_test   (PowerShell: $env:TEST_DATABASE_URL = "...")
    python db/tests/test_collaborations_payments_flask.py

Each test creates its own rows (e-mails ending in @example.invalid) and deletes them afterwards.
Paid payments are protected by the trigger trg_protect_final_payments, so the clean-up disables that
trigger for the length of one transaction; this is only done on the test database.
Logging in uses the session directly (user_id + csrf_token), like the creator/campaign tests, so the
tests do not depend on the login routes.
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
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "postgresql:///teamsql_emir_test")
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ.setdefault("SECRET_KEY", "collaborations-payments-test-secret")
sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402


def sql(query, params=None, fetch="one"):
    with psycopg.connect(TEST_DATABASE_URL, row_factory=dict_row, autocommit=True) as conn:
        cur = conn.execute(query, params)
        if fetch == "one":
            return cur.fetchone() if cur.description else None
        return cur.fetchall()


class CollaborationsPaymentsFlaskTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        name = sql("SELECT current_database() AS name")["name"]
        if "test" not in name.lower():
            raise RuntimeError("These tests must use a dedicated test database (its name must contain 'test').")
        cls.app = create_app()
        cls.app.config.update(TESTING=True)

    # ── fixtures ──────────────────────────────────────────────────────────────────────────
    def setUp(self):
        self.client = self.app.test_client()
        self.user_ids, self.niche_ids, self.campaign_ids = [], [], []
        self.niche_id = self.create_niche()
        self.brand_id = self.create_brand("Payments Test Brand")
        self.other_brand_id = self.create_brand("Other Test Brand")
        self.creator_id = self.create_creator("Payments Test Creator")
        self.other_creator_id = self.create_creator("Other Test Creator")
        self.admin_id = self.create_user("admin")
        self.campaign_id = self.create_campaign(self.brand_id, budget=5000)
        self.collaboration_id = self.create_collaboration(self.campaign_id, self.creator_id, fee=1000)

    def tearDown(self):
        with psycopg.connect(TEST_DATABASE_URL) as conn:          # one transaction
            conn.execute("SET session_replication_role = replica")   # cleanup: skip the guard triggers of schema.sql
            conn.execute("ALTER TABLE payments DISABLE TRIGGER trg_protect_final_payments")
            conn.execute("""DELETE FROM payments p USING collaborations co
                            WHERE p.collaboration_id = co.collaboration_id AND co.campaign_id = ANY(%s)""",
                         (self.campaign_ids,))
            conn.execute("ALTER TABLE payments ENABLE TRIGGER trg_protect_final_payments")
            conn.execute("""DELETE FROM performance_metrics pm USING deliverables d, collaborations co
                            WHERE pm.deliverable_id = d.deliverable_id
                              AND d.collaboration_id = co.collaboration_id AND co.campaign_id = ANY(%s)""",
                         (self.campaign_ids,))
            conn.execute("""DELETE FROM deliverables d USING collaborations co
                            WHERE d.collaboration_id = co.collaboration_id AND co.campaign_id = ANY(%s)""",
                         (self.campaign_ids,))
            conn.execute("DELETE FROM collaborations WHERE campaign_id = ANY(%s)", (self.campaign_ids,))
            conn.execute("DELETE FROM applications WHERE campaign_id = ANY(%s)", (self.campaign_ids,))
            conn.execute("DELETE FROM invitations WHERE campaign_id = ANY(%s)", (self.campaign_ids,))
            conn.execute("DELETE FROM campaigns WHERE campaign_id = ANY(%s)", (self.campaign_ids,))
            conn.execute("DELETE FROM creators WHERE creator_id = ANY(%s)", (self.user_ids,))
            conn.execute("DELETE FROM brands WHERE brand_id = ANY(%s)", (self.user_ids,))
            conn.execute("DELETE FROM users WHERE user_id = ANY(%s)", (self.user_ids,))
            conn.execute("DELETE FROM niches WHERE niche_id = ANY(%s)", (self.niche_ids,))

    def create_user(self, role):
        user_id = sql("INSERT INTO users (email, password_hash, role) VALUES (%s, %s, %s) RETURNING user_id",
                      (f"emir-{uuid.uuid4().hex}@example.invalid", "test-only-not-a-login-hash", role))["user_id"]
        self.user_ids.append(user_id)
        return user_id

    def create_niche(self):
        niche_id = sql("INSERT INTO niches (name) VALUES (%s) RETURNING niche_id",
                       (f"Payments test {uuid.uuid4().hex[:12]}",))["niche_id"]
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

    def create_campaign(self, brand_id, budget=5000, title="Payments test campaign"):
        campaign_id = sql(
            """INSERT INTO campaigns (brand_id, niche_id, title, requirements, budget, start_date, end_date)
               VALUES (%s, %s, %s, 'Test', %s, %s, %s) RETURNING campaign_id""",
            (brand_id, self.niche_id, title, budget, date.today(), date.today() + timedelta(days=30)))["campaign_id"]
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

    def add_deliverable(self, status):
        submitted = status != "pending"
        return sql(
            """INSERT INTO deliverables (collaboration_id, title, due_date, content_url, status,
                                         submitted_at, approved_at)
               VALUES (%s, 'Test video', %s, %s, %s, %s, %s) RETURNING deliverable_id""",
            (self.collaboration_id, date.today() + timedelta(days=7),
             "https://example.invalid/post" if submitted else None, status,
             "now" if submitted else None, "now" if status == "approved" else None))["deliverable_id"]

    def add_payment(self, amount, status="pending"):
        return sql("""INSERT INTO payments (collaboration_id, amount, status, paid_at)
                      VALUES (%s, %s, %s, CASE WHEN %s = 'paid' THEN now() END) RETURNING payment_id""",
                   (self.collaboration_id, amount, status, status))["payment_id"]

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

    def payments(self):
        return sql("SELECT payment_id, amount, status FROM payments WHERE collaboration_id = %s ORDER BY payment_id",
                   (self.collaboration_id,), fetch="all")

    def collaboration_status(self):
        return sql("SELECT status FROM collaborations WHERE collaboration_id = %s", (self.collaboration_id,))["status"]

    # ── FR-10: viewing ────────────────────────────────────────────────────────────────────
    def test_guest_cannot_open_collaborations(self):
        response = self.client.get(f"/collaborations/{self.collaboration_id}")
        self.assertIn(response.status_code, (302, 401))          # 302 once the login page exists

    def test_both_parties_and_admin_see_collaboration_others_get_403(self):
        for user_id in (self.brand_id, self.creator_id, self.admin_id):
            self.assertEqual(self.get_as(user_id, f"/collaborations/{self.collaboration_id}").status_code, 200)
        for user_id in (self.other_brand_id, self.other_creator_id):
            self.assertEqual(self.get_as(user_id, f"/collaborations/{self.collaboration_id}").status_code, 403)
        self.assertEqual(self.get_as(self.brand_id, "/collaborations/2147483000").status_code, 404)

    def test_list_shows_only_own_collaborations_with_filters(self):
        other_campaign = self.create_campaign(self.other_brand_id)
        self.create_collaboration(other_campaign, self.other_creator_id)
        html = self.get_as(self.brand_id, "/collaborations").get_data(as_text=True)
        self.assertIn("Payments Test Creator", html)
        self.assertNotIn("Other Test Creator", html)
        html = self.get_as(self.creator_id, f"/collaborations?campaign_id={self.campaign_id}&status=active").get_data(as_text=True)
        self.assertIn(f"/collaborations/{self.collaboration_id}", html)
        html = self.get_as(self.brand_id, "/collaborations?status=completed").get_data(as_text=True)
        self.assertIn("No collaborations found.", html)
        html = self.get_as(self.brand_id, "/collaborations?status=everything").get_data(as_text=True)
        self.assertIn("Choose a valid status.", html)

    # ── FR-13 / NFR-08: payments ──────────────────────────────────────────────────────────
    def test_brand_records_payment_and_marks_it_paid(self):
        response = self.post_as(self.brand_id, f"/collaborations/{self.collaboration_id}/payments",
                                {"amount": "400,50", "note": "first instalment"})
        self.assertEqual(response.status_code, 302)
        (payment,) = self.payments()
        self.assertEqual((str(payment["amount"]), payment["status"]), ("400.50", "pending"))
        self.post_as(self.brand_id, f"/payments/{payment['payment_id']}/paid")
        row = sql("SELECT status, paid_at IS NOT NULL AS has_time FROM payments WHERE payment_id = %s",
                  (payment["payment_id"],))
        self.assertEqual((row["status"], row["has_time"]), ("paid", True))

    def test_payment_above_agreed_fee_is_refused_and_input_kept(self):
        self.add_payment(700, "paid")
        response = self.post_as(self.brand_id, f"/collaborations/{self.collaboration_id}/payments",
                                {"amount": "300.01", "note": "too much"})
        html = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn("At most 300.00 can still be recorded", html)
        self.assertIn('value="300.01"', html)                   # the typed value stays in the form
        self.assertIn("field-error", html)
        self.assertEqual(len(self.payments()), 1)
        self.post_as(self.brand_id, f"/collaborations/{self.collaboration_id}/payments", {"amount": "300"})
        self.assertEqual(sum(p["amount"] for p in self.payments()), 1000)

    def test_invalid_amounts_show_field_error(self):
        for amount in ("abc", "0", "-5", "1.234", "99999999999", "NaN", ""):
            html = self.post_as(self.brand_id, f"/collaborations/{self.collaboration_id}/payments",
                                {"amount": amount}).get_data(as_text=True)
            self.assertIn("Enter a positive amount with at most two decimals.", html, amount)
        self.assertEqual(self.payments(), [])

    def test_only_the_owning_brand_records_and_changes_payments(self):
        path = f"/collaborations/{self.collaboration_id}/payments"
        self.assertEqual(self.post_as(self.creator_id, path, {"amount": "10"}).status_code, 403)
        self.assertEqual(self.post_as(self.other_brand_id, path, {"amount": "10"}).status_code, 403)
        payment_id = self.add_payment(100)
        self.assertEqual(self.post_as(self.other_brand_id, f"/payments/{payment_id}/paid").status_code, 403)
        self.assertEqual(self.payments()[0]["status"], "pending")

    def test_paid_payment_is_final_and_cannot_be_deleted(self):
        paid = self.add_payment(200, "paid")
        self.post_as(self.brand_id, f"/payments/{paid}/failed")          # paid -> failed is refused
        self.assertEqual(self.payments()[0]["status"], "paid")
        response = self.post_as(self.admin_id, f"/payments/{paid}/delete")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(self.payments()), 1)               # the trigger kept the row
        html = self.get_as(self.admin_id, f"/collaborations/{self.collaboration_id}").get_data(as_text=True)
        self.assertIn("is paid and cannot be deleted", html)
        failed = self.add_payment(100, "failed")
        self.post_as(self.admin_id, f"/payments/{failed}/delete")
        self.assertEqual([p["payment_id"] for p in self.payments()], [paid])
        self.assertEqual(self.post_as(self.brand_id, f"/payments/{paid}/delete").status_code, 403)

    # ── FR-10: complete / cancel ──────────────────────────────────────────────────────────
    def test_complete_requires_at_least_one_deliverable_all_approved(self):
        path = f"/collaborations/{self.collaboration_id}/complete"
        self.post_as(self.brand_id, path)
        self.assertEqual(self.collaboration_status(), "active")          # no deliverable yet
        self.add_deliverable("approved")
        submitted = self.add_deliverable("submitted")
        self.post_as(self.brand_id, path)
        self.assertEqual(self.collaboration_status(), "active")          # one is not approved
        self.assertEqual(self.post_as(self.creator_id, path).status_code, 403)
        sql("UPDATE deliverables SET status = 'approved', approved_at = now() WHERE deliverable_id = %s",
            (submitted,))
        self.add_payment(100)                                            # pending payment does not block it
        self.post_as(self.brand_id, path)
        self.assertEqual(self.collaboration_status(), "completed")

    def test_creator_cancels_and_pending_payments_fail(self):
        self.add_payment(100, "paid")
        self.add_payment(200)
        self.post_as(self.creator_id, f"/collaborations/{self.collaboration_id}/cancel")
        self.assertEqual(self.collaboration_status(), "cancelled")
        self.assertEqual([p["status"] for p in self.payments()], ["paid", "failed"])
        self.post_as(self.brand_id, f"/collaborations/{self.collaboration_id}/payments", {"amount": "10"})
        html = self.client.get(f"/collaborations/{self.collaboration_id}").get_data(as_text=True)
        self.assertIn("No payments can be recorded for a cancelled collaboration.", html)
        self.assertEqual(len(self.payments()), 2)
        self.assertEqual(self.post_as(self.other_creator_id,
                                      f"/collaborations/{self.collaboration_id}/cancel").status_code, 403)

    def test_cancel_is_refused_after_an_approved_deliverable(self):
        self.add_deliverable("approved")
        self.post_as(self.brand_id, f"/collaborations/{self.collaboration_id}/cancel")
        self.assertEqual(self.collaboration_status(), "active")

    # ── Admin: delete an unused collaboration (Milestone 2 delete rule) ────────────────────
    def test_admin_deletes_only_an_unused_collaboration(self):
        path = f"/collaborations/{self.collaboration_id}/delete"
        detail = f"/collaborations/{self.collaboration_id}"
        self.assertIn("Delete collaboration", self.get_as(self.admin_id, detail).get_data(as_text=True))
        self.assertNotIn("Delete collaboration", self.get_as(self.brand_id, detail).get_data(as_text=True))
        self.assertEqual(self.post_as(self.brand_id, path).status_code, 403)
        self.assertEqual(self.post_as(self.creator_id, path).status_code, 403)
        payment = self.add_payment(100, "failed")                        # a payment blocks the deletion
        self.assertEqual(self.post_as(self.admin_id, path).status_code, 302)
        html = self.client.get(detail).get_data(as_text=True)
        self.assertIn("Not deleted: only a collaboration without deliverables and payments can be deleted.", html)
        self.assertEqual(self.collaboration_status(), "active")
        sql("DELETE FROM payments WHERE payment_id = %s", (payment,))
        deliverable = self.add_deliverable("pending")                    # so does a deliverable
        self.post_as(self.admin_id, path)
        self.assertEqual(self.collaboration_status(), "active")
        sql("DELETE FROM deliverables WHERE deliverable_id = %s", (deliverable,))
        source = sql("SELECT application_id FROM collaborations WHERE collaboration_id = %s",
                     (self.collaboration_id,))["application_id"]
        response = self.post_as(self.admin_id, path)                     # unused: deleted
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/collaborations"))
        self.assertIsNone(sql("SELECT 1 AS x FROM collaborations WHERE collaboration_id = %s", (self.collaboration_id,)))
        self.assertEqual(sql("SELECT status FROM applications WHERE application_id = %s", (source,))["status"],
                         "accepted")                                     # the source request is kept
        self.assertEqual(self.post_as(self.admin_id, path).status_code, 404)

    # ── FR-13: payment history ────────────────────────────────────────────────────────────
    def test_creator_sees_only_own_payment_history_with_totals(self):
        self.add_payment(300, "paid")
        self.add_payment(150)
        other_campaign = self.create_campaign(self.other_brand_id)
        other_collab = self.create_collaboration(other_campaign, self.other_creator_id, fee=900)
        sql("INSERT INTO payments (collaboration_id, amount) VALUES (%s, 777)", (other_collab,))
        html = self.get_as(self.creator_id, "/payments").get_data(as_text=True)
        self.assertIn("My earnings", html)
        self.assertIn("<strong>Paid:</strong> 300.00", html)
        self.assertIn("<strong>Pending:</strong> 150.00", html)
        self.assertNotIn("777", html)
        html = self.get_as(self.creator_id, "/payments?status=paid").get_data(as_text=True)
        self.assertNotIn("150.00</td>", html)
        self.assertEqual(self.get_as(self.brand_id, "/payments").status_code, 200)

    # ── FR-15: campaign report (Q-05) ─────────────────────────────────────────────────────
    def test_campaign_report_shows_money_and_latest_engagement(self):
        self.add_payment(400, "paid")
        self.add_payment(100)
        deliverable_id = self.add_deliverable("approved")
        for day, views in ((0, 1000), (1, 2500)):              # cumulative: the latest is 2500, not 3500
            sql("""INSERT INTO performance_metrics (deliverable_id, measured_on, views, likes, comments, clicks)
                   VALUES (%s, %s, %s, %s, %s, %s)""",
                (deliverable_id, date.today() - timedelta(days=1 - day), views, views // 10, views // 100, 5))
        html = self.get_as(self.brand_id, "/reports/campaigns").get_data(as_text=True)
        self.assertIn("Payments test campaign", html)
        self.assertIn("<td class=\"num\">1000.00</td>", html)          # committed
        self.assertIn("<td class=\"num\">400.00</td>", html)           # paid
        self.assertIn("<td class=\"num\">600.00</td>", html)           # outstanding
        self.assertIn("<td class=\"num\">2,500</td>", html)            # latest views, not 3,500
        self.assertIn("11.00 %", html)                                 # (250 + 25) / 2500
        self.assertEqual(self.get_as(self.creator_id, "/reports/campaigns").status_code, 403)
        html = self.get_as(self.admin_id, f"/reports/campaigns?brand_id={self.brand_id}").get_data(as_text=True)
        self.assertIn("Payments test campaign", html)

    def test_campaign_report_paginates_with_totals_over_all_campaigns(self):
        for i in range(20):
            self.create_campaign(self.brand_id, budget=100, title=f"Extra campaign {i:02d}")
        first = self.get_as(self.brand_id, "/reports/campaigns").get_data(as_text=True)
        second = self.get_as(self.brand_id, "/reports/campaigns?page=2").get_data(as_text=True)
        self.assertIn("21 campaign(s)", first)
        self.assertIn(">Next<", first)
        self.assertEqual(second.count("<span class=\"badge\">open</span>"), 1)
        self.assertIn("<td class=\"num\">7000.00</td>", first)          # total budget 5000 + 20 x 100
        self.assertIn("<td class=\"num\">7000.00</td>", second)

    def test_campaign_budget_is_never_overcommitted(self):
        small = self.create_campaign(self.brand_id, budget=500, title="Small budget campaign")
        self.create_collaboration(small, self.other_creator_id, fee=300)
        with self.assertRaises(psycopg.errors.RaiseException):        # trg_guard_collaboration: 300 + 300 > 500
            self.create_collaboration(small, self.creator_id, fee=300)
        html = self.get_as(self.brand_id, "/reports/campaigns").get_data(as_text=True)
        self.assertIn('<td class="num ">200.00</td>', html)              # uncommitted budget of the campaign

    # ── helpers for the matching routes (FR-07 / FR-09, NFR-05) ──────────────────────────────
    def test_create_from_application_and_double_accept_rolls_back(self):
        from db import execute, transaction
        from routes.collaborations import CollaborationExists, create_from_application, create_from_invitation
        campaign_id = self.create_campaign(self.brand_id)
        application_id = sql("""INSERT INTO applications (campaign_id, creator_id, proposed_fee, status, resolved_at)
                                VALUES (%s, %s, 650, 'accepted', now()) RETURNING application_id""",
                             (campaign_id, self.other_creator_id))["application_id"]
        invitation_id = sql("""INSERT INTO invitations (campaign_id, creator_id, offered_fee)
                               VALUES (%s, %s, 700) RETURNING invitation_id""",
                            (campaign_id, self.other_creator_id))["invitation_id"]
        with self.app.test_request_context():
            with transaction():
                row = create_from_application(application_id)
            self.assertIsNotNone(row)
            with self.assertRaises(CollaborationExists):
                with transaction():                      # the creator accepts the invitation at the same time
                    execute("UPDATE invitations SET status = 'accepted', resolved_at = now() "
                            "WHERE invitation_id = %(id)s AND status = 'pending'", {"id": invitation_id})
                    create_from_invitation(invitation_id)
        # the second accept was rolled back completely: invitation still pending, one collaboration
        self.assertEqual(sql("SELECT status FROM invitations WHERE invitation_id = %s", (invitation_id,))["status"],
                         "pending")
        self.assertEqual(sql("SELECT count(*) AS n FROM collaborations WHERE campaign_id = %s", (campaign_id,))["n"], 1)
        self.assertEqual(sql("SELECT agreed_fee FROM collaborations WHERE campaign_id = %s",
                             (campaign_id,))["agreed_fee"], 650)

    # ── shared skeleton ───────────────────────────────────────────────────────────────────
    def test_csrf_blocks_post_without_token(self):
        self.login(self.brand_id)
        response = self.client.post(f"/collaborations/{self.collaboration_id}/payments", data={"amount": "10"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.payments(), [])

    def test_huge_page_number_does_not_crash(self):
        response = self.get_as(self.brand_id, "/collaborations?page=99999999999999999999999")
        self.assertEqual(response.status_code, 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
