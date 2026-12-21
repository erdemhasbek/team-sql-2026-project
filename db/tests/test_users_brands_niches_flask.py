"""Flask tests for users, brands and niches (owner: Derya Karadeniz).
FR-01 (register, login, logout, own account), FR-02 (brand profile, public brand pages),
FR-16 (admin user management, platform report Q-01), niche management by admins,
NFR-01 (bcrypt, password rules), NFR-02 (redirect to login / 403) and CSRF.

Run against a dedicated, empty test database that was initialised with schema.sql:
    createdb teamsql_test
    psql -d teamsql_test -f schema.sql
    TEST_DATABASE_URL=postgresql://postgres@localhost:5432/teamsql_test python db/tests/test_users_brands_niches_flask.py

Each test creates its own rows (e-mails ending in @example.invalid, niche and industry names
starting with "derya test") and deletes them afterwards. The Q-01 test creates paid payments; like
the collaborations/payments tests, the clean-up switches the payments trigger off inside its own
transaction to remove them. Most tests log in by writing user_id and
csrf_token into the session, like the other members' Flask tests; the log-in tests use the real form.
"""
import html
import os
import re
import sys
import unittest
import uuid
from pathlib import Path

import bcrypt
import psycopg
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[2]
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "postgresql:///teamsql_test")
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ.setdefault("SECRET_KEY", "users-brands-niches-flask-test-secret-key")
sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402

PASSWORD = "Derya-Test-123"
PASSWORD_HASH = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(rounds=4)).decode()


def sql(query, params=None, fetch="one"):
    with psycopg.connect(TEST_DATABASE_URL, row_factory=dict_row, autocommit=True) as conn:
        cur = conn.execute(query, params)
        if fetch == "one":
            return cur.fetchone() if cur.description else None
        return cur.fetchall()


class UsersBrandsNichesFlaskTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        name = sql("SELECT current_database() AS name")["name"]
        if "test" not in name.lower():
            raise RuntimeError("These tests must use a dedicated test database (its name must contain 'test').")
        cls.app = create_app()
        cls.app.config["TESTING"] = True

    def setUp(self):
        self.client = self.app.test_client()
        self.tag = uuid.uuid4().hex[:10]
        self.user_ids, self.niche_ids, self.campaign_ids, self.collaboration_ids = [], [], [], []
        self.industry = f"derya test industry {self.tag}"
        self.admin_id = self.create_user("admin")
        self.brand_id = self.create_brand("Derya Test Brand")
        self.creator_id = self.create_user("creator")
        sql("INSERT INTO creators (creator_id, display_name, main_platform) VALUES (%s, 'Derya Test Creator', 'youtube')",
            (self.creator_id,))
        self.niche_id = self.create_niche()

    def tearDown(self):
        with psycopg.connect(TEST_DATABASE_URL) as conn:          # one transaction, FK order
            conn.execute("SET session_replication_role = replica")   # cleanup: skip the guard triggers of schema.sql
            if self.collaboration_ids:   # paid payments are protected by trg_protect_final_payments
                conn.execute("ALTER TABLE payments DISABLE TRIGGER trg_protect_final_payments")
                conn.execute("DELETE FROM payments WHERE collaboration_id = ANY(%s)", (self.collaboration_ids,))
                conn.execute("ALTER TABLE payments ENABLE TRIGGER trg_protect_final_payments")
            conn.execute("DELETE FROM collaborations WHERE collaboration_id = ANY(%s)", (self.collaboration_ids,))
            conn.execute("DELETE FROM applications WHERE campaign_id = ANY(%s)", (self.campaign_ids,))
            conn.execute("DELETE FROM campaigns WHERE campaign_id = ANY(%s)", (self.campaign_ids,))
            conn.execute("SET session_replication_role = origin")    # users: ON DELETE CASCADE removes brands and creators
            conn.execute("DELETE FROM creator_niches WHERE creator_id = ANY(%s)", (self.user_ids,))
            conn.execute("DELETE FROM users WHERE user_id = ANY(%s) OR email LIKE %s",
                         (self.user_ids, f"%{self.tag}%@example.invalid"))
            conn.execute("DELETE FROM niches WHERE niche_id = ANY(%s) OR name LIKE %s",
                         (self.niche_ids, f"derya test%{self.tag}%"))

    # ── fixtures ─────────────────────────────────────────────────────────────────────────
    def email(self, prefix="user"):
        return f"derya-{prefix}-{self.tag}-{uuid.uuid4().hex[:6]}@example.invalid"

    def create_user(self, role, status="active", email=None):
        user_id = sql("INSERT INTO users (email, password_hash, role, status) VALUES (%s, %s, %s, %s) RETURNING user_id",
                      (email or self.email(role), PASSWORD_HASH, role, status))["user_id"]
        self.user_ids.append(user_id)
        return user_id

    def create_brand(self, name, status="active"):
        brand_id = self.create_user("brand", status)
        sql("INSERT INTO brands (brand_id, company_name, industry) VALUES (%s, %s, %s)",
            (brand_id, f"{name} {self.tag}", self.industry))
        return brand_id

    def create_niche(self, name=None):
        niche_id = sql("INSERT INTO niches (name) VALUES (%s) RETURNING niche_id",
                       (name or f"derya test niche {self.tag} {uuid.uuid4().hex[:4]}",))["niche_id"]
        self.niche_ids.append(niche_id)
        return niche_id

    def create_campaign(self, brand_id, title="Derya test campaign", status="open", budget=5000):
        campaign_id = sql(
            """INSERT INTO campaigns (brand_id, niche_id, title, requirements, budget, start_date, end_date, status)
               VALUES (%s, %s, %s, 'Test requirements', %s, CURRENT_DATE, CURRENT_DATE + 30, %s)
               RETURNING campaign_id""",
            (brand_id, self.niche_id, title, budget, status))["campaign_id"]
        self.campaign_ids.append(campaign_id)
        return campaign_id

    # ── helpers ──────────────────────────────────────────────────────────────────────────
    def login_as(self, user_id):
        with self.client.session_transaction() as session:
            session["user_id"] = user_id
            session["csrf_token"] = "test-token"

    def anonymous_token(self):
        with self.client.session_transaction() as session:
            session.clear()
            session["csrf_token"] = "test-token"

    def post(self, path, data=None, follow=True):
        return self.client.post(path, data={"csrf_token": "test-token", **(data or {})},
                                follow_redirects=follow)

    @staticmethod
    def text(response):
        return html.unescape(response.get_data(as_text=True))

    def user(self, email):
        return sql("SELECT user_id, email, role, status, password_hash FROM users WHERE email = %s", (email,))

    # ── FR-01: register ──────────────────────────────────────────────────────────────────
    def test_register_brand_normalises_email_and_hashes_password(self):
        self.anonymous_token()
        email = self.email("reg")
        r = self.post("/register", {"email": "  " + email.upper() + " ", "password": "Passw0rd!", "role": "brand"})
        self.assertIn("Account created successfully", self.text(r))
        row = self.user(email)
        self.assertIsNotNone(row, "e-mail must be stored trimmed and in lower case")
        self.assertEqual(row["role"], "brand")
        self.assertNotEqual(row["password_hash"], "Passw0rd!")
        self.assertTrue(bcrypt.checkpw(b"Passw0rd!", row["password_hash"].encode()))
        with self.client.session_transaction() as session:
            self.assertEqual(session["user_id"], row["user_id"])

    def test_register_rejects_admin_role_short_password_and_bad_emails(self):
        cases = [
            ({"email": self.email("adm"), "password": "Passw0rd!", "role": "admin"}, "Role must be"),
            ({"email": self.email("short"), "password": "abc", "role": "creator"}, "at least 8"),
            ({"email": "İnci-" + self.email("tr"), "password": "Passw0rd!", "role": "creator"}, "valid ASCII e-mail"),
            ({"email": "a" * 250 + self.email("long"), "password": "Passw0rd!", "role": "creator"}, "valid ASCII e-mail"),
            ({"email": "no-at-sign", "password": "Passw0rd!", "role": "creator"}, "valid ASCII e-mail"),
        ]
        for data, message in cases:
            with self.subTest(message=message, email=data["email"][:20]):
                self.anonymous_token()
                r = self.post("/register", data)
                self.assertEqual(r.status_code, 200)
                self.assertIn(message, self.text(r))
                self.assertIsNone(self.user(data["email"].strip().lower()))

    def test_register_duplicate_email_is_refused(self):
        email = self.email("dup")
        self.create_user("creator", email=email)
        self.anonymous_token()
        r = self.post("/register", {"email": email, "password": "Passw0rd!", "role": "brand"})
        self.assertIn("already exists", self.text(r))
        self.assertEqual(sql("SELECT COUNT(*) AS n FROM users WHERE email = %s", (email,))["n"], 1)

    # ── FR-01, NFR-01: login and logout ──────────────────────────────────────────────────
    def test_login_success_wrong_password_and_case_insensitive_email(self):
        email = self.email("login")
        user_id = self.create_user("creator", email=email)
        self.anonymous_token()
        r = self.post("/login", {"email": email, "password": "wrong-password"})
        self.assertIn("Invalid e-mail or password", self.text(r))
        with self.client.session_transaction() as session:
            self.assertNotIn("user_id", session)
        self.anonymous_token()
        r = self.post("/login", {"email": email.upper(), "password": PASSWORD})
        self.assertIn("Logged in successfully", self.text(r))
        with self.client.session_transaction() as session:
            self.assertEqual(session["user_id"], user_id)

    def test_login_unknown_email_gives_the_same_message(self):
        self.anonymous_token()
        r = self.post("/login", {"email": self.email("nobody"), "password": PASSWORD})
        self.assertIn("Invalid e-mail or password", self.text(r))

    def test_suspended_user_cannot_log_in_and_is_logged_out(self):
        email = self.email("susp")
        user_id = self.create_user("creator", status="suspended", email=email)
        self.anonymous_token()
        r = self.post("/login", {"email": email, "password": PASSWORD})
        self.assertIn("suspended", self.text(r))
        sql("UPDATE users SET status = 'active' WHERE user_id = %s", (user_id,))
        self.login_as(user_id)
        sql("UPDATE users SET status = 'suspended' WHERE user_id = %s", (user_id,))
        r = self.client.get("/account")
        self.assertEqual(r.status_code, 302, "a user suspended meanwhile is logged out at the next request")
        self.assertIn("/login", r.headers["Location"])

    def test_logout_clears_the_session(self):
        self.login_as(self.creator_id)
        self.post("/logout")
        with self.client.session_transaction() as session:
            self.assertNotIn("user_id", session)

    def test_login_redirects_only_to_local_next_urls(self):
        email = self.email("next")
        self.create_user("brand", email=email)
        self.anonymous_token()
        r = self.post("/login?next=/brands", {"email": email, "password": PASSWORD}, follow=False)
        self.assertTrue(r.headers["Location"].endswith("/brands"))
        self.anonymous_token()
        r = self.post("/login?next=//evil.example.com", {"email": email, "password": PASSWORD}, follow=False)
        self.assertNotIn("evil.example.com", r.headers["Location"])

    # ── FR-01: own account ───────────────────────────────────────────────────────────────
    def test_account_email_change_requires_current_password(self):
        email = self.email("acc")
        user_id = self.create_user("creator", email=email)
        self.login_as(user_id)
        new_email = self.email("acc-new")
        r = self.post("/account", {"email": new_email, "current_password": "", "new_password": ""})
        self.assertIn("Current password is incorrect", self.text(r))
        self.assertIsNotNone(self.user(email))
        r = self.post("/account", {"email": new_email, "current_password": PASSWORD, "new_password": ""})
        self.assertIn("Account updated", self.text(r))
        self.assertIsNotNone(self.user(new_email))

    def test_account_password_change(self):
        email = self.email("pw")
        user_id = self.create_user("creator", email=email)
        self.login_as(user_id)
        r = self.post("/account", {"email": email, "current_password": PASSWORD, "new_password": "short"})
        self.assertIn("at least 8", self.text(r))
        r = self.post("/account", {"email": email, "current_password": PASSWORD, "new_password": "NewPassw0rd!"})
        self.assertIn("Account updated", self.text(r))
        self.assertTrue(bcrypt.checkpw(b"NewPassw0rd!", self.user(email)["password_hash"].encode()))

    # ── FR-02: brand profile ─────────────────────────────────────────────────────────────
    def test_brand_profile_create_update_and_validation(self):
        brand_id = self.create_user("brand")
        self.login_as(brand_id)
        r = self.client.get("/brands/profile")
        self.assertIn('<select name="industry"', self.text(r))
        r = self.post("/brands/profile", {"company_name": "Derya Co", "industry": "Tech", "website": "", "description": ""})
        self.assertIn("select an industry", self.text(r))
        r = self.post("/brands/profile", {"company_name": "Derya Co", "industry": "Technology",
                                          "website": "javascript:alert(1)", "description": ""})
        self.assertIn("must start with http", self.text(r))
        self.assertIn('value="Derya Co"', self.text(r), "the form keeps the entered values")
        self.assertIsNone(sql("SELECT 1 AS x FROM brands WHERE brand_id = %s", (brand_id,)))
        r = self.post("/brands/profile", {"company_name": "Derya Co", "industry": "Technology",
                                          "website": "https://derya.example.com", "description": "d"})
        self.assertIn("Brand profile created", self.text(r))
        r = self.post("/brands/profile", {"company_name": "Derya Co 2", "industry": "Finance",
                                          "website": "", "description": ""})
        self.assertIn("Brand profile updated", self.text(r))
        row = sql("SELECT company_name, industry, website FROM brands WHERE brand_id = %s", (brand_id,))
        self.assertEqual((row["company_name"], row["industry"], row["website"]), ("Derya Co 2", "Finance", None))

    def test_brand_profile_access_control(self):
        r = self.client.get("/brands/profile")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login", r.headers["Location"])
        self.login_as(self.creator_id)
        self.assertEqual(self.client.get("/brands/profile").status_code, 403)

    # ── FR-02: public brand pages ────────────────────────────────────────────────────────
    def test_public_brand_page_paginates_and_hides_suspended_brands(self):
        for i in range(25):
            self.create_campaign(self.brand_id, title=f"Derya paged campaign {i:02d}")
        self.create_campaign(self.brand_id, title="Derya closed campaign", status="closed")
        p1 = self.text(self.client.get(f"/brands/{self.brand_id}"))
        p2 = self.text(self.client.get(f"/brands/{self.brand_id}?page=2"))
        t1 = set(re.findall(r"Derya paged campaign \d\d", p1))
        t2 = set(re.findall(r"Derya paged campaign \d\d", p2))
        self.assertEqual((len(t1), len(t2)), (20, 5))
        self.assertFalse(t1 & t2)
        self.assertNotIn("Derya closed campaign", p1 + p2)
        self.assertNotIn("@example.invalid", p1, "the public page never shows the e-mail")
        self.assertEqual(self.client.get(f"/brands/{self.brand_id}?page=99999999999999999999").status_code, 200)
        sql("UPDATE users SET status = 'suspended' WHERE user_id = %s", (self.brand_id,))
        self.assertEqual(self.client.get(f"/brands/{self.brand_id}").status_code, 404)
        self.assertNotIn(f"Derya Test Brand {self.tag}", self.text(self.client.get("/brands")))

    # ── niches: list for everyone, management for admins ─────────────────────────────────
    def test_niche_list_links_depend_on_role(self):
        name = sql("SELECT name FROM niches WHERE niche_id = %s", (self.niche_id,))["name"]
        for user_id, creators_link, manage in ((None, False, False), (self.creator_id, False, False),
                                               (self.brand_id, True, False), (self.admin_id, False, True)):
            with self.subTest(user_id=user_id):
                if user_id:
                    self.login_as(user_id)
                else:
                    self.anonymous_token()
                page = self.text(self.client.get("/niches"))
                self.assertIn(name, page)
                self.assertEqual(">Creators</a>" in page, creators_link)
                self.assertEqual("Add niche" in page, manage)

    def test_admin_creates_renames_and_deletes_a_niche(self):
        self.login_as(self.admin_id)
        name = f"derya test new {self.tag}"
        r = self.post("/niches/new", {"name": "  " + name.upper() + "  "})
        self.assertIn(f"Niche '{name}' added", self.text(r))
        row = sql("SELECT niche_id FROM niches WHERE name = %s", (name,))
        self.assertIsNotNone(row, "the name is stored trimmed and in lower case")
        self.niche_ids.append(row["niche_id"])
        renamed = f"derya test renamed {self.tag}"
        r = self.post(f"/niches/{row['niche_id']}/rename", {"name": renamed})
        self.assertIn("renamed to", self.text(r))
        self.assertEqual(sql("SELECT name FROM niches WHERE niche_id = %s", (row["niche_id"],))["name"], renamed)
        r = self.post(f"/niches/{row['niche_id']}/delete")
        self.assertIn(f"Niche '{renamed}' deleted", self.text(r))
        self.assertIsNone(sql("SELECT 1 AS x FROM niches WHERE niche_id = %s", (row["niche_id"],)))

    def test_niche_validation_and_duplicates(self):
        self.login_as(self.admin_id)
        existing = sql("SELECT name FROM niches WHERE niche_id = %s", (self.niche_id,))["name"]
        before = sql("SELECT COUNT(*) AS n FROM niches")["n"]
        for data, message in (({"name": "   "}, "required"), ({"name": "x" * 61}, "at most 60"),
                              ({"name": existing.upper()}, "already exists")):
            with self.subTest(message=message):
                self.assertIn(message, self.text(self.post("/niches/new", data)))
        self.assertEqual(sql("SELECT COUNT(*) AS n FROM niches")["n"], before)
        other = self.create_niche()
        r = self.post(f"/niches/{other}/rename", {"name": existing})
        self.assertIn("already exists", self.text(r))
        self.assertNotEqual(sql("SELECT name FROM niches WHERE niche_id = %s", (other,))["name"], existing)
        self.assertIn("Niche not found", self.text(self.post("/niches/999999999/delete")))

    def test_niche_in_use_cannot_be_deleted_and_rename_keeps_references(self):
        campaign_id = self.create_campaign(self.brand_id)
        sql("INSERT INTO creator_niches (creator_id, niche_id) VALUES (%s, %s)", (self.creator_id, self.niche_id))
        self.login_as(self.admin_id)
        r = self.post(f"/niches/{self.niche_id}/delete")
        self.assertIn("cannot be deleted", self.text(r))
        self.assertIsNotNone(sql("SELECT 1 AS x FROM niches WHERE niche_id = %s", (self.niche_id,)))
        renamed = f"derya test in use {self.tag}"
        self.post(f"/niches/{self.niche_id}/rename", {"name": renamed})
        row = sql("""SELECT n.name FROM campaigns c JOIN niches n ON n.niche_id = c.niche_id
                     WHERE c.campaign_id = %s""", (campaign_id,))
        self.assertEqual(row["name"], renamed, "references use niche_id, so they follow the new name")

    def test_only_admins_manage_niches(self):
        for user_id, status in ((self.brand_id, 403), (self.creator_id, 403)):
            with self.subTest(user_id=user_id):
                self.login_as(user_id)
                for path in ("/niches/new", f"/niches/{self.niche_id}/rename", f"/niches/{self.niche_id}/delete"):
                    self.assertEqual(self.post(path, {"name": "derya test hack"}, follow=False).status_code, status)
        self.anonymous_token()
        r = self.post("/niches/new", {"name": "derya test guest"}, follow=False)
        self.assertEqual(r.status_code, 302)
        self.assertIsNone(sql("SELECT 1 AS x FROM niches WHERE name LIKE 'derya test hack%%' OR name = 'derya test guest'"))

    # ── FR-16: admin user management ─────────────────────────────────────────────────────
    def test_admin_user_list_filters(self):
        self.login_as(self.admin_id)
        r = self.text(self.client.get(f"/admin/users?role=creator&q={self.tag}"))
        creator_email = sql("SELECT email FROM users WHERE user_id = %s", (self.creator_id,))["email"]
        brand_email = sql("SELECT email FROM users WHERE user_id = %s", (self.brand_id,))["email"]
        self.assertIn(creator_email, r)
        self.assertNotIn(brand_email, r)
        r = self.text(self.client.get("/admin/users?q=%25"))
        self.assertIn("No users match", r, "% in the search box is a literal character, not a wildcard")

    def test_admin_suspends_and_reactivates_but_not_itself(self):
        self.login_as(self.admin_id)
        r = self.post(f"/admin/users/{self.creator_id}/status")
        self.assertIn("Suspended", self.text(r))
        self.assertEqual(sql("SELECT status FROM users WHERE user_id = %s", (self.creator_id,))["status"], "suspended")
        r = self.post(f"/admin/users/{self.creator_id}/status")
        self.assertIn("Reactivated", self.text(r))
        self.assertEqual(sql("SELECT status FROM users WHERE user_id = %s", (self.creator_id,))["status"], "active")
        r = self.post(f"/admin/users/{self.admin_id}/status")
        self.assertIn("cannot suspend your own", self.text(r))
        self.assertEqual(sql("SELECT status FROM users WHERE user_id = %s", (self.admin_id,))["status"], "active")

    def test_admin_delete_rules(self):
        self.login_as(self.admin_id)
        self.create_campaign(self.brand_id)
        r = self.post(f"/admin/users/{self.brand_id}/delete")
        self.assertIn("Cannot delete this account", self.text(r))
        self.assertIsNotNone(sql("SELECT 1 AS x FROM brands WHERE brand_id = %s", (self.brand_id,)))
        other_admin = self.create_user("admin")
        r = self.post(f"/admin/users/{other_admin}/delete")
        self.assertIn("cannot be deleted", self.text(r))
        free_brand = self.create_brand("Derya Free Brand")
        r = self.post(f"/admin/users/{free_brand}/delete")
        self.assertIn("Deleted user", self.text(r))
        self.assertIsNone(sql("SELECT 1 AS x FROM users WHERE user_id = %s", (free_brand,)))
        self.assertIsNone(sql("SELECT 1 AS x FROM brands WHERE brand_id = %s", (free_brand,)), "profile removed by CASCADE")

    def test_admin_pages_are_forbidden_for_other_roles(self):
        for user_id in (self.brand_id, self.creator_id):
            with self.subTest(user_id=user_id):
                self.login_as(user_id)
                self.assertEqual(self.client.get("/admin/users").status_code, 403)
                self.assertEqual(self.client.get("/admin/report").status_code, 403)
                self.assertEqual(self.post(f"/admin/users/{self.admin_id}/status", follow=False).status_code, 403)

    # ── Q-01: platform report ────────────────────────────────────────────────────────────
    def test_q01_counts_each_collaboration_once_despite_several_payments(self):
        open_campaign = self.create_campaign(self.brand_id)
        self.create_campaign(self.brand_id, title="Derya closed", status="closed")
        application_id = sql(
            """INSERT INTO applications (campaign_id, creator_id, proposed_fee, status, resolved_at)
               VALUES (%s, %s, 1000, 'accepted', now()) RETURNING application_id""",
            (open_campaign, self.creator_id))["application_id"]
        collaboration_id = sql(
            """INSERT INTO collaborations (campaign_id, creator_id, application_id, agreed_fee)
               VALUES (%s, %s, %s, 1000) RETURNING collaboration_id""",
            (open_campaign, self.creator_id, application_id))["collaboration_id"]
        self.collaboration_ids.append(collaboration_id)
        for amount, status in ((300, "paid"), (200, "paid"), (100, "pending")):
            sql("""INSERT INTO payments (collaboration_id, amount, status, paid_at)
                   VALUES (%s, %s, %s, CASE WHEN %s = 'paid' THEN now() END)""",
                (collaboration_id, amount, status, status))
        self.login_as(self.admin_id)
        page = self.text(self.client.get("/admin/report"))
        row = re.search(re.escape(self.industry) + r"</[^>]+>(.*?)</tr>", page, re.S)
        self.assertIsNotNone(row, "the fixture industry appears in Q-01")
        cells = re.findall(r">\s*([\d.]+)\s*<", row.group(1))
        # brands, open campaigns, collaborations, committed fees, paid total
        self.assertEqual(cells[:5], ["1", "1", "1", "1000.00", "500.00"])

    # ── CSRF ─────────────────────────────────────────────────────────────────────────────
    def test_post_without_csrf_token_is_rejected(self):
        self.login_as(self.admin_id)
        r = self.client.post("/niches/new", data={"name": "derya test no token"})
        self.assertEqual(r.status_code, 400)
        self.assertIsNone(sql("SELECT 1 AS x FROM niches WHERE name = 'derya test no token'"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
