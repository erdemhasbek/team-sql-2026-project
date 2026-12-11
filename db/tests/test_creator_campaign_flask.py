import os
import sys
import threading
import time
import unittest
import uuid
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import psycopg
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[2]
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql:///teamsql_ceren_test"
)
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ.setdefault("SECRET_KEY", "creator-campaign-test-secret")
sys.path.insert(0, str(ROOT))

from app import create_app


class CreatorCampaignFlaskTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with psycopg.connect(TEST_DATABASE_URL, row_factory=dict_row) as conn:
            database_name = conn.execute("SELECT current_database() AS name").fetchone()["name"]
        if "test" not in database_name.lower():
            raise RuntimeError("Functional tests must use a dedicated test database.")
        cls.app = create_app()
        cls.app.config.update(TESTING=True)

    def setUp(self):
        self.client = self.app.test_client()
        self.user_ids = []
        self.creator_ids = []
        self.brand_ids = []
        self.niche_ids = []
        self.campaign_ids = []

        self.niche_id = self.create_niche()
        self.other_niche_id = self.create_niche()
        self.creator_user_id = self.create_user("creator")
        self.creator_id = self.create_creator("Eligible Creator", niche_id=self.niche_id)
        self.other_creator_id = self.create_creator(
            "Other Creator", platform="instagram", followers=20_000_000, niche_id=self.niche_id
        )
        self.brand_id = self.create_brand("Audit Brand")
        self.other_brand_id = self.create_brand("Other Audit Brand")
        self.campaign_id = self.create_campaign()

    def tearDown(self):
        with psycopg.connect(TEST_DATABASE_URL, row_factory=dict_row) as conn:
            conn.execute(
                """DELETE FROM payments p
                   USING collaborations co
                   WHERE p.collaboration_id = co.collaboration_id
                     AND (co.campaign_id = ANY(%s) OR co.creator_id = ANY(%s))""",
                (self.campaign_ids, self.creator_ids),
            )
            conn.execute(
                "DELETE FROM collaborations WHERE campaign_id = ANY(%s) OR creator_id = ANY(%s)",
                (self.campaign_ids, self.creator_ids),
            )
            conn.execute(
                "DELETE FROM applications WHERE campaign_id = ANY(%s) OR creator_id = ANY(%s)",
                (self.campaign_ids, self.creator_ids),
            )
            conn.execute(
                "DELETE FROM invitations WHERE campaign_id = ANY(%s) OR creator_id = ANY(%s)",
                (self.campaign_ids, self.creator_ids),
            )
            conn.execute("DELETE FROM campaigns WHERE campaign_id = ANY(%s)", (self.campaign_ids,))
            conn.execute("DELETE FROM creator_niches WHERE creator_id = ANY(%s)", (self.creator_ids,))
            conn.execute("DELETE FROM creators WHERE creator_id = ANY(%s)", (self.creator_ids,))
            conn.execute("DELETE FROM brands WHERE brand_id = ANY(%s)", (self.brand_ids,))
            conn.execute("DELETE FROM users WHERE user_id = ANY(%s)", (self.user_ids,))
            conn.execute("DELETE FROM niches WHERE niche_id = ANY(%s)", (self.niche_ids,))

    def create_user(self, role):
        email = f"audit-{uuid.uuid4().hex}@example.invalid"
        with psycopg.connect(TEST_DATABASE_URL, row_factory=dict_row) as conn:
            user_id = conn.execute(
                "INSERT INTO users(email, password_hash, role) VALUES (%s, %s, %s) RETURNING user_id",
                (email, "test-only-not-a-login-hash", role),
            ).fetchone()["user_id"]
        self.user_ids.append(user_id)
        return user_id

    def create_niche(self):
        name = f"Audit {uuid.uuid4().hex[:16]}"
        with psycopg.connect(TEST_DATABASE_URL, row_factory=dict_row) as conn:
            niche_id = conn.execute(
                "INSERT INTO niches(name) VALUES (%s) RETURNING niche_id", (name,)
            ).fetchone()["niche_id"]
        self.niche_ids.append(niche_id)
        return niche_id

    def create_brand(self, company_name):
        brand_id = self.create_user("brand")
        with psycopg.connect(TEST_DATABASE_URL) as conn:
            conn.execute(
                "INSERT INTO brands(brand_id, company_name, industry) VALUES (%s, %s, %s)",
                (brand_id, f"{company_name} {uuid.uuid4().hex[:8]}", "Testing"),
            )
        self.brand_ids.append(brand_id)
        return brand_id

    def create_creator(self, display_name, platform="youtube", followers=1234, niche_id=None):
        creator_id = self.create_user("creator")
        with psycopg.connect(TEST_DATABASE_URL) as conn:
            conn.execute(
                """INSERT INTO creators
                   (creator_id, display_name, bio, main_platform, follower_count)
                   VALUES (%s, %s, %s, %s, %s)""",
                (creator_id, display_name, f"{display_name} public bio", platform, followers),
            )
            if niche_id is not None:
                conn.execute(
                    "INSERT INTO creator_niches(creator_id, niche_id) VALUES (%s, %s)",
                    (creator_id, niche_id),
                )
        self.creator_ids.append(creator_id)
        return creator_id

    def create_campaign(self, brand_id=None, title="Audit Search Campaign", niche_id=None):
        brand_id = self.brand_id if brand_id is None else brand_id
        niche_id = self.niche_id if niche_id is None else niche_id
        with psycopg.connect(TEST_DATABASE_URL, row_factory=dict_row) as conn:
            campaign_id = conn.execute(
                """INSERT INTO campaigns
                   (brand_id, niche_id, title, requirements, budget, start_date, end_date)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)
                   RETURNING campaign_id""",
                (
                    brand_id,
                    niche_id,
                    f"{title} {uuid.uuid4().hex[:8]}",
                    "Special requirement for hiking video content",
                    2500,
                    date.today(),
                    date.today() + timedelta(days=30),
                ),
            ).fetchone()["campaign_id"]
        self.campaign_ids.append(campaign_id)
        return campaign_id

    def create_application(self, campaign_id, creator_id, status="pending"):
        with psycopg.connect(TEST_DATABASE_URL, row_factory=dict_row) as conn:
            if status == "pending":
                return conn.execute(
                    """INSERT INTO applications(campaign_id, creator_id, proposed_fee)
                       VALUES (%s, %s, 100) RETURNING application_id""",
                    (campaign_id, creator_id),
                ).fetchone()["application_id"]
            return conn.execute(
                """INSERT INTO applications
                   (campaign_id, creator_id, proposed_fee, status, resolved_at)
                   VALUES (%s, %s, 100, %s, now()) RETURNING application_id""",
                (campaign_id, creator_id, status),
            ).fetchone()["application_id"]

    def create_invitation(self, campaign_id, creator_id):
        with psycopg.connect(TEST_DATABASE_URL, row_factory=dict_row) as conn:
            return conn.execute(
                """INSERT INTO invitations(campaign_id, creator_id, offered_fee)
                   VALUES (%s, %s, 100) RETURNING invitation_id""",
                (campaign_id, creator_id),
            ).fetchone()["invitation_id"]

    def create_collaboration(self, campaign_id, creator_id):
        application_id = self.create_application(campaign_id, creator_id, status="accepted")
        with psycopg.connect(TEST_DATABASE_URL, row_factory=dict_row) as conn:
            return conn.execute(
                """INSERT INTO collaborations(campaign_id, creator_id, application_id, agreed_fee)
                   VALUES (%s, %s, %s, 100) RETURNING collaboration_id""",
                (campaign_id, creator_id, application_id),
            ).fetchone()["collaboration_id"]

    def query_one(self, sql, params=None):
        with psycopg.connect(TEST_DATABASE_URL, row_factory=dict_row) as conn:
            return conn.execute(sql, params).fetchone()

    def session(self, user_id):
        with self.client.session_transaction() as session:
            session["user_id"] = user_id
            session["csrf_token"] = "test-token"

    def post_as(self, user_id, path, data):
        self.session(user_id)
        return self.client.post(path, data={"csrf_token": "test-token", **data})

    def campaign_form(self, title="Created by audit", **overrides):
        values = {
            "title": title,
            "requirements": "Create a short video",
            "niche_id": str(self.niche_id),
            "budget": "2500.00",
            "start_date": date.today().isoformat(),
            "end_date": (date.today() + timedelta(days=30)).isoformat(),
        }
        values.update(overrides)
        return values

    def test_creator_profile_create_view_update_and_niches(self):
        response = self.post_as(
            self.creator_user_id,
            "/creators/profile",
            {
                "display_name": "Created Creator",
                "bio": "First bio",
                "main_platform": "youtube",
                "follower_count": "1234",
                "niche_ids": [str(self.niche_id)],
            },
        )
        self.assertEqual(response.status_code, 302)
        response = self.client.get("/creators/profile")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Created Creator", response.data)

        response = self.post_as(
            self.creator_user_id,
            "/creators/profile",
            {
                "display_name": "Updated Creator",
                "bio": "Updated bio",
                "main_platform": "tiktok",
                "follower_count": "2345",
                "niche_ids": [str(self.niche_id), str(self.other_niche_id)],
            },
        )
        self.assertEqual(response.status_code, 302)
        profile = self.query_one(
            "SELECT display_name, main_platform, follower_count FROM creators WHERE creator_id=%s",
            (self.creator_user_id,),
        )
        niches = self.query_one(
            "SELECT array_agg(niche_id ORDER BY niche_id) AS ids FROM creator_niches WHERE creator_id=%s",
            (self.creator_user_id,),
        )
        self.assertEqual(profile["display_name"], "Updated Creator")
        self.assertEqual(profile["main_platform"], "tiktok")
        self.assertEqual(profile["follower_count"], 2345)
        self.assertEqual(niches["ids"], sorted([self.niche_id, self.other_niche_id]))

        response = self.post_as(
            self.creator_user_id,
            "/creators/profile",
            {
                "display_name": "No Niche Creator",
                "bio": "",
                "main_platform": "youtube",
                "follower_count": "0",
            },
        )
        self.assertEqual(response.status_code, 302)
        empty_niches = self.query_one(
            "SELECT count(*) AS total FROM creator_niches WHERE creator_id=%s",
            (self.creator_user_id,),
        )
        self.assertEqual(empty_niches["total"], 0)

    def test_creator_profile_cannot_change_another_user(self):
        self.session(self.creator_user_id)
        response = self.client.post(
            "/creators/profile",
            data={
                "csrf_token": "test-token",
                "creator_id": str(self.creator_id),
                "display_name": "Only My Profile",
                "bio": "Own profile",
                "main_platform": "youtube",
                "follower_count": "100",
                "niche_ids": [str(self.niche_id)],
            },
        )
        self.assertEqual(response.status_code, 302)
        other = self.query_one(
            "SELECT display_name FROM creators WHERE creator_id=%s", (self.creator_id,)
        )
        own = self.query_one(
            "SELECT display_name FROM creators WHERE creator_id=%s", (self.creator_user_id,)
        )
        self.assertEqual(other["display_name"], "Eligible Creator")
        self.assertEqual(own["display_name"], "Only My Profile")

    def test_suspended_creator_cannot_open_profile(self):
        with psycopg.connect(TEST_DATABASE_URL) as conn:
            conn.execute("UPDATE users SET status='suspended' WHERE user_id=%s", (self.creator_id,))
        self.session(self.creator_id)
        response = self.client.get("/creators/profile")
        self.assertIn(response.status_code, (401, 302))
        with self.client.session_transaction() as session:
            self.assertNotIn("user_id", session)

    def test_campaign_create_view_and_edit(self):
        response = self.post_as(
            self.brand_id,
            "/brands/campaigns/new",
            self.campaign_form(title="Audit Created Campaign"),
        )
        self.assertEqual(response.status_code, 302)
        campaign = self.query_one(
            "SELECT campaign_id FROM campaigns WHERE title=%s", ("Audit Created Campaign",)
        )
        self.assertIsNotNone(campaign)
        campaign_id = campaign["campaign_id"]
        self.campaign_ids.append(campaign_id)

        detail = self.client.get(f"/brands/campaigns/{campaign_id}")
        self.assertEqual(detail.status_code, 200)
        self.assertIn(b"Audit Created Campaign", detail.data)
        response = self.post_as(
            self.brand_id,
            f"/brands/campaigns/{campaign_id}/edit",
            self.campaign_form(title="Audit Edited Campaign", budget="3000.00"),
        )
        self.assertEqual(response.status_code, 302)
        updated = self.query_one(
            "SELECT title, budget FROM campaigns WHERE campaign_id=%s", (campaign_id,)
        )
        self.assertEqual(updated["title"], "Audit Edited Campaign")
        self.assertEqual(str(updated["budget"]), "3000.00")

    def test_matching_links_are_rendered_for_the_expected_roles(self):
        search_url = f"/campaigns?{urlencode({'keyword': 'Audit Search Campaign'})}"
        guest_response = self.client.get(search_url)
        self.assertNotIn(f"/campaigns/{self.campaign_id}/apply".encode(), guest_response.data)

        self.session(self.creator_id)
        creator_response = self.client.get(search_url)
        self.assertIn(f'href="/campaigns/{self.campaign_id}/apply"'.encode(), creator_response.data)

        self.session(self.brand_id)
        brand_response = self.client.get(search_url)
        self.assertNotIn(f"/campaigns/{self.campaign_id}/apply".encode(), brand_response.data)

        detail = self.client.get(f"/brands/campaigns/{self.campaign_id}")
        self.assertIn(
            f'href="/brands/campaigns/{self.campaign_id}/applications"'.encode(),
            detail.data,
        )
        invitation_link = f"/brands/invitations?campaign_id={self.campaign_id}".encode()
        self.assertIn(invitation_link, detail.data)

        invitable = self.client.get(
            f"/brands/campaigns/{self.campaign_id}/invitable-creators"
        )
        self.assertIn(
            f'href="/brands/campaigns/{self.campaign_id}/invite/{self.creator_id}"'.encode(),
            invitable.data,
        )

    def test_another_brand_cannot_change_campaign(self):
        response = self.post_as(
            self.other_brand_id,
            f"/brands/campaigns/{self.campaign_id}/edit",
            self.campaign_form(title="Unauthorized edit"),
        )
        self.assertEqual(response.status_code, 404)
        response = self.post_as(
            self.other_brand_id,
            f"/brands/campaigns/{self.campaign_id}/close",
            {},
        )
        self.assertEqual(response.status_code, 403)
        campaign = self.query_one(
            "SELECT title, status FROM campaigns WHERE campaign_id=%s", (self.campaign_id,)
        )
        self.assertIn("Audit Search Campaign", campaign["title"])
        self.assertEqual(campaign["status"], "open")

    def test_campaign_close_cancels_pending_requests_and_reopen_works(self):
        self.create_application(self.campaign_id, self.creator_id)
        self.create_invitation(self.campaign_id, self.creator_id)
        response = self.post_as(
            self.brand_id, f"/brands/campaigns/{self.campaign_id}/close", {}
        )
        self.assertEqual(response.status_code, 302)
        states = self.query_one(
            """SELECT c.status AS campaign_status, a.status AS application_status,
                      a.resolved_at AS application_resolved, i.status AS invitation_status,
                      i.resolved_at AS invitation_resolved
               FROM campaigns c
               JOIN applications a USING (campaign_id)
               JOIN invitations i USING (campaign_id)
               WHERE c.campaign_id=%s AND a.creator_id=%s AND i.creator_id=%s""",
            (self.campaign_id, self.creator_id, self.creator_id),
        )
        self.assertEqual(states["campaign_status"], "closed")
        self.assertEqual(states["application_status"], "cancelled")
        self.assertIsNotNone(states["application_resolved"])
        self.assertEqual(states["invitation_status"], "cancelled")
        self.assertIsNotNone(states["invitation_resolved"])

        response = self.post_as(
            self.brand_id, f"/brands/campaigns/{self.campaign_id}/reopen", {}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            self.query_one(
                "SELECT status FROM campaigns WHERE campaign_id=%s", (self.campaign_id,)
            )["status"],
            "open",
        )

    def test_repeated_campaign_close_and_reopen_show_clear_messages(self):
        response = self.post_as(
            self.brand_id, f"/brands/campaigns/{self.campaign_id}/close", {}
        )
        self.assertEqual(response.status_code, 302)
        response = self.post_as(
            self.brand_id, f"/brands/campaigns/{self.campaign_id}/close", {}
        )
        self.assertEqual(response.status_code, 302)
        detail = self.client.get(response.location)
        self.assertIn(b"Campaign is already closed.", detail.data)

        response = self.post_as(
            self.brand_id, f"/brands/campaigns/{self.campaign_id}/reopen", {}
        )
        self.assertEqual(response.status_code, 302)
        response = self.post_as(
            self.brand_id, f"/brands/campaigns/{self.campaign_id}/reopen", {}
        )
        self.assertEqual(response.status_code, 302)
        detail = self.client.get(response.location)
        self.assertIn(b"Campaign is already open.", detail.data)

    def test_campaign_without_dependencies_can_be_deleted(self):
        response = self.post_as(
            self.brand_id, f"/brands/campaigns/{self.campaign_id}/delete", {}
        )
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(
            self.query_one(
                "SELECT campaign_id FROM campaigns WHERE campaign_id=%s", (self.campaign_id,)
            )
        )

    def test_campaign_with_each_business_dependency_cannot_be_deleted(self):
        for dependency in ("application", "invitation", "collaboration"):
            with self.subTest(dependency=dependency):
                campaign_id = self.create_campaign(title=f"Dependency {dependency}")
                if dependency == "application":
                    self.create_application(campaign_id, self.creator_id)
                elif dependency == "invitation":
                    self.create_invitation(campaign_id, self.creator_id)
                else:
                    self.create_collaboration(campaign_id, self.creator_id)
                response = self.post_as(
                    self.brand_id, f"/brands/campaigns/{campaign_id}/delete", {}
                )
                self.assertEqual(response.status_code, 302)
                self.assertIsNotNone(
                    self.query_one(
                        "SELECT campaign_id FROM campaigns WHERE campaign_id=%s",
                        (campaign_id,),
                    )
                )

    def test_invalid_budget_and_dates_do_not_create_campaign(self):
        for values in (
            self.campaign_form(title="Invalid Infinite Budget", budget="Infinity"),
            self.campaign_form(
                title="Invalid Date Range",
                start_date=(date.today() + timedelta(days=2)).isoformat(),
                end_date=date.today().isoformat(),
            ),
            self.campaign_form(title="Invalid Date", start_date="not-a-date"),
        ):
            response = self.post_as(self.brand_id, "/brands/campaigns/new", values)
            self.assertEqual(response.status_code, 200)
            self.assertIn(b"error", response.data.lower())
        count = self.query_one(
            "SELECT count(*) AS total FROM campaigns WHERE title LIKE 'Invalid %'",
        )
        self.assertEqual(count["total"], 0)

    def test_campaign_search_filters_and_guest_access(self):
        filters = (
            {"niche_id": str(self.niche_id)},
            {"keyword": "Special requirement"},
            {"min_budget": "2400", "max_budget": "2600"},
            {
                "start_from": date.today().isoformat(),
                "end_to": (date.today() + timedelta(days=30)).isoformat(),
            },
            {
                "niche_id": str(self.niche_id),
                "keyword": "Audit Search Campaign",
                "min_budget": "2500",
                "max_budget": "2500",
                "start_from": date.today().isoformat(),
                "end_to": (date.today() + timedelta(days=30)).isoformat(),
            },
        )
        for query in filters:
            with self.subTest(query=query):
                response = self.client.get(f"/campaigns?{urlencode(query)}")
                self.assertEqual(response.status_code, 200)
                self.assertIn(b"Audit Search Campaign", response.data)

    def test_campaign_search_excludes_expired_open_campaigns_and_counts_consistently(self):
        expired_id = self.create_campaign(title="Expiration expired")
        active_id = self.create_campaign(title="Expiration active")
        with psycopg.connect(TEST_DATABASE_URL) as conn:
            conn.execute(
                """UPDATE campaigns
                   SET title=CASE WHEN campaign_id=%s THEN 'Expiration active'
                                  ELSE 'Expiration expired' END,
                       start_date=CASE WHEN campaign_id=%s THEN CURRENT_DATE
                                       ELSE CURRENT_DATE - 30 END,
                       end_date=CASE WHEN campaign_id=%s THEN CURRENT_DATE + 30
                                     ELSE CURRENT_DATE - 1 END
                   WHERE campaign_id = ANY(%s)""",
                (active_id, active_id, active_id, [expired_id, active_id]),
            )
        response = self.client.get(
            f"/campaigns?{urlencode({'keyword': 'Expiration'})}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"1 matching campaign(s)", response.data)
        self.assertIn(b"Expiration active", response.data)
        self.assertNotIn(b"Expiration expired", response.data)

    def test_expired_open_campaign_cannot_list_invitable_creators(self):
        campaign_id = self.create_campaign(title="Expired invite target")
        with psycopg.connect(TEST_DATABASE_URL) as conn:
            conn.execute(
                """UPDATE campaigns
                   SET start_date=CURRENT_DATE - 30, end_date=CURRENT_DATE - 1
                   WHERE campaign_id=%s""",
                (campaign_id,),
            )
        self.session(self.brand_id)
        response = self.client.get(
            f"/brands/campaigns/{campaign_id}/invitable-creators",
            follow_redirects=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"This campaign has already ended.", response.data)
        self.assertNotIn(b"Eligible Creator", response.data)

    def test_campaign_search_application_count_matches(self):
        self.create_application(self.campaign_id, self.creator_id)
        self.create_application(self.campaign_id, self.other_creator_id)
        response = self.client.get(
            f"/campaigns?{urlencode({'keyword': 'Audit Search Campaign'})}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'<td class="num">2</td>', response.data)

    def test_campaign_budget_cannot_be_lower_than_commitments_but_can_equal(self):
        self.create_collaboration(self.campaign_id, self.creator_id)
        with psycopg.connect(TEST_DATABASE_URL) as conn:
            conn.execute(
                "UPDATE collaborations SET agreed_fee=1500 WHERE campaign_id=%s",
                (self.campaign_id,),
            )

        response = self.post_as(
            self.brand_id,
            f"/brands/campaigns/{self.campaign_id}/edit",
            self.campaign_form(title="Rejected lower budget", budget="1499.99"),
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"cannot be lower than existing commitments (1500.00)", response.data)
        self.assertEqual(
            str(self.query_one(
                "SELECT budget FROM campaigns WHERE campaign_id=%s", (self.campaign_id,)
            )["budget"]),
            "2500.00",
        )

        response = self.post_as(
            self.brand_id,
            f"/brands/campaigns/{self.campaign_id}/edit",
            self.campaign_form(title="Equal commitment budget", budget="1500.00"),
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            str(self.query_one(
                "SELECT budget FROM campaigns WHERE campaign_id=%s", (self.campaign_id,)
            )["budget"]),
            "1500.00",
        )

    def test_cancelled_collaboration_is_excluded_from_budget_commitments(self):
        collaboration_id = self.create_collaboration(self.campaign_id, self.creator_id)
        with psycopg.connect(TEST_DATABASE_URL) as conn:
            conn.execute(
                """UPDATE collaborations
                   SET agreed_fee=1500, status='cancelled', ended_at=now()
                   WHERE collaboration_id=%s""",
                (collaboration_id,),
            )
        response = self.post_as(
            self.brand_id,
            f"/brands/campaigns/{self.campaign_id}/edit",
            self.campaign_form(title="Budget without cancelled fee", budget="100.00"),
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            str(self.query_one(
                "SELECT budget FROM campaigns WHERE campaign_id=%s", (self.campaign_id,)
            )["budget"]),
            "100.00",
        )

    def test_campaign_edit_racing_with_matching_acceptance_preserves_budget_limit(self):
        application_id = self.create_application(self.campaign_id, self.creator_id)
        with psycopg.connect(TEST_DATABASE_URL) as conn:
            conn.execute(
                "UPDATE applications SET proposed_fee=1500 WHERE application_id=%s",
                (application_id,),
            )

        import routes.matching as matching_routes

        acceptance_locked_campaign = threading.Event()
        release_acceptance = threading.Event()
        edit_started = threading.Event()
        worker_errors = []
        accept_responses = []
        edit_responses = []
        original_check = matching_routes.check_accept_allowed

        def pause_after_campaign_lock(campaign, fee, creator_active):
            acceptance_locked_campaign.set()
            if not release_acceptance.wait(5):
                raise TimeoutError("Timed out while coordinating the concurrency test.")
            return original_check(campaign, fee, creator_active)

        def post_as_user(user_id, path, values, responses):
            try:
                client = self.app.test_client()
                with client.session_transaction() as session:
                    session["user_id"] = user_id
                    session["csrf_token"] = "test-token"
                responses.append(
                    client.post(path, data={"csrf_token": "test-token", **values})
                )
            except BaseException as error:
                worker_errors.append(error)

        matching_routes.check_accept_allowed = pause_after_campaign_lock
        accept_thread = threading.Thread(
            target=post_as_user,
            args=(
                self.brand_id,
                f"/applications/{application_id}/accept",
                {"seen_fee": "1500.00"},
                accept_responses,
            ),
        )
        edit_thread = threading.Thread(
            target=lambda: (
                edit_started.set(),
                post_as_user(
                    self.brand_id,
                    f"/brands/campaigns/{self.campaign_id}/edit",
                    self.campaign_form(title="Concurrent lower budget", budget="1000.00"),
                    edit_responses,
                ),
            )
        )
        try:
            accept_thread.start()
            self.assertTrue(acceptance_locked_campaign.wait(5))
            edit_thread.start()
            self.assertTrue(edit_started.wait(5))
            time.sleep(0.15)
        finally:
            release_acceptance.set()
            accept_thread.join(10)
            if edit_thread.ident is not None:
                edit_thread.join(10)
            matching_routes.check_accept_allowed = original_check

        self.assertFalse(accept_thread.is_alive())
        self.assertFalse(edit_thread.is_alive())
        self.assertEqual(worker_errors, [])
        self.assertEqual(len(accept_responses), 1)
        self.assertEqual(accept_responses[0].status_code, 302)
        self.assertEqual(len(edit_responses), 1)
        self.assertEqual(edit_responses[0].status_code, 200)
        self.assertIn(b"cannot be lower than existing commitments (1500.00)", edit_responses[0].data)

        values = self.query_one(
            """SELECT c.budget,
                      (SELECT COALESCE(SUM(co.agreed_fee), 0)
                       FROM collaborations co
                       WHERE co.campaign_id=c.campaign_id AND co.status <> 'cancelled') AS committed
               FROM campaigns c WHERE c.campaign_id=%s""",
            (self.campaign_id,),
        )
        self.assertEqual(str(values["budget"]), "2500.00")
        self.assertEqual(str(values["committed"]), "1500.00")

    def test_creator_search_filters_and_guest_public_profile(self):
        self.session(self.brand_id)
        queries = (
            {"niche_id": str(self.niche_id)},
            {"platform": "instagram"},
            {"min_followers": "400", "max_followers": "500"},
            {
                "niche_id": str(self.niche_id),
                "platform": "youtube",
                "min_followers": "1200",
                "max_followers": "1300",
            },
        )
        for query in queries:
            with self.subTest(query=query):
                response = self.client.get(f"/creators/search?{urlencode(query)}")
                self.assertEqual(response.status_code, 200)
                self.assertIn(b"Search creators", response.data)
        response = self.client.get(
            f"/creators/search?{urlencode({'niche_id': self.niche_id, 'platform': 'instagram', 'min_followers': '20000000', 'max_followers': '20000000'})}"
        )
        self.assertIn(b"Other Creator", response.data)
        self.assertNotIn(b"Eligible Creator", response.data)

        guest = self.app.test_client()
        response = guest.get(f"/creators/{self.creator_id}")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Eligible Creator", response.data)
        self.assertIn(b"public bio", response.data)
        email = self.query_one("SELECT email FROM users WHERE user_id=%s", (self.creator_id,))["email"]
        self.assertNotIn(email.encode(), response.data)

    def test_invitable_creators_exclude_existing_relationships(self):
        applied = self.create_creator("Already Applied", niche_id=self.niche_id)
        invited = self.create_creator("Already Invited", niche_id=self.niche_id)
        collaborated = self.create_creator("Already Collaborated", niche_id=self.niche_id)
        wrong_niche = self.create_creator(
            "Wrong Niche", niche_id=self.other_niche_id
        )
        self.create_application(self.campaign_id, applied)
        self.create_invitation(self.campaign_id, invited)
        self.create_collaboration(self.campaign_id, collaborated)

        response = self.client.get(
            f"/brands/campaigns/{self.campaign_id}/invitable-creators"
        )
        self.assertEqual(response.status_code, 302)
        redirect = urlsplit(response.location)
        self.assertEqual(redirect.path, "/login")
        self.assertEqual(
            parse_qs(redirect.query).get("next"),
            [f"/brands/campaigns/{self.campaign_id}/invitable-creators"],
        )

        self.session(self.other_brand_id)
        response = self.client.get(
            f"/brands/campaigns/{self.campaign_id}/invitable-creators"
        )
        self.assertEqual(response.status_code, 404)

        self.session(self.brand_id)
        response = self.client.get(
            f"/brands/campaigns/{self.campaign_id}/invitable-creators"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Eligible Creator", response.data)
        self.assertIn(b"Other Creator", response.data)
        for excluded in (b"Already Applied", b"Already Invited", b"Already Collaborated", b"Wrong Niche"):
            self.assertNotIn(excluded, response.data)

    def test_invitable_creators_reject_closed_campaign(self):
        self.session(self.brand_id)
        self.post_as(self.brand_id, f"/brands/campaigns/{self.campaign_id}/close", {})
        response = self.client.get(
            f"/brands/campaigns/{self.campaign_id}/invitable-creators"
        )
        self.assertEqual(response.status_code, 302)

    def test_campaign_search_pagination_preserves_filters(self):
        for index in range(21):
            self.create_campaign(title=f"Audit Page Campaign {index + 1:02d}")
        query = {
            "keyword": "Audit Page Campaign",
            "niche_id": str(self.niche_id),
            "page": "2",
        }
        response = self.client.get(f"/campaigns?{urlencode(query)}")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"21 matching campaign(s)", response.data)
        self.assertIn(b"Audit Page Campaign 21", response.data)
        self.assertIn(b"keyword=", response.data)
        self.assertIn(b"niche_id=", response.data)

    def test_creator_search_pagination_preserves_filters(self):
        for index in range(21):
            self.create_creator(
                f"Audit Page Creator {index + 1:02d}",
                platform="youtube",
                followers=200 + index,
                niche_id=self.niche_id,
            )
        self.session(self.brand_id)
        query = {
            "platform": "youtube",
            "min_followers": "200",
            "max_followers": "220",
            "page": "2",
        }
        response = self.client.get(f"/creators/search?{urlencode(query)}")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"21 active creator(s)", response.data)
        self.assertIn(b"Audit Page Creator 01", response.data)
        self.assertIn(b"platform=youtube", response.data)
        self.assertIn(b"min_followers=200", response.data)

    def test_empty_campaign_search_results(self):
        response = self.client.get(
            f"/campaigns?{urlencode({'keyword': 'no-match-' + uuid.uuid4().hex})}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"No open campaigns match these filters.", response.data)

    def test_invalid_search_filters_do_not_fall_back_to_broad_results(self):
        response = self.client.get(
            f"/campaigns?{urlencode({'niche_id': '2147483648', 'min_budget': 'Infinity'})}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Niche filter must be a valid integer.", response.data)
        self.assertIn(b"Minimum budget is invalid.", response.data)
        self.assertIn(b"No open campaigns match these filters.", response.data)

        self.session(self.brand_id)
        response = self.client.get(
            f"/creators/search?{urlencode({'platform': 'invalid', 'min_followers': '1000', 'max_followers': '10'})}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Choose a valid platform.", response.data)
        self.assertIn(b"Minimum followers cannot be greater than maximum followers.", response.data)
        self.assertIn(b"No active creators match these filters.", response.data)

        response = self.client.get(
            f"/brands/campaigns/{self.campaign_id}/invitable-creators"
            "?min_followers=1000&max_followers=10"
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"No eligible creators found.", response.data)

    def test_csrf_blocks_post_without_token(self):
        self.session(self.brand_id)
        response = self.client.post(
            "/brands/campaigns/new", data=self.campaign_form(title="CSRF rejected")
        )
        self.assertEqual(response.status_code, 400)
        self.assertIsNone(
            self.query_one(
                "SELECT campaign_id FROM campaigns WHERE title='CSRF rejected'"
            )
        )

    def test_failed_creator_niche_update_rolls_back_profile_and_niches(self):
        invalid_niche = self.other_niche_id + 1_000_000
        before = self.query_one(
            "SELECT display_name FROM creators WHERE creator_id=%s", (self.creator_id,)
        )["display_name"]
        response = self.post_as(
            self.creator_id,
            "/creators/profile",
            {
                "display_name": "Must Roll Back",
                "bio": "Invalid niche should undo every update",
                "main_platform": "youtube",
                "follower_count": "999",
                "niche_ids": [str(invalid_niche)],
            },
        )
        self.assertEqual(response.status_code, 200)
        current = self.query_one(
            "SELECT display_name FROM creators WHERE creator_id=%s", (self.creator_id,)
        )["display_name"]
        niches = self.query_one(
            "SELECT array_agg(niche_id) AS ids FROM creator_niches WHERE creator_id=%s",
            (self.creator_id,),
        )["ids"]
        self.assertEqual(current, before)
        self.assertEqual(niches, [self.niche_id])


if __name__ == "__main__":
    unittest.main(verbosity=2)
