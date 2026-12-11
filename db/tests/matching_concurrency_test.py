"""NFR-05 concurrency test for applications and invitations (owner: Erdem Hasbek).

Real simultaneous requests (threads, each with its own Flask test client and database connection):

  1. double accept   the brand accepts the application while the creator accepts the invitation of the
                     same pair: exactly one collaboration, the other request ends up cancelled
  2. budget race     several applications are accepted at the same moment; together they do not fit into
                     the budget: the committed total never exceeds the budget
  3. apply vs close  a creator applies while the brand closes the campaign: no pending application may
                     remain on a closed campaign

Run against the test database (name must contain "test"), created with schema.sql:
    TEST_DATABASE_URL=postgresql://postgres@localhost:5432/teamsql_test python db/tests/matching_concurrency_test.py
"""
import sys
import threading
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_matching_flask import MatchingFixtures, create_app, sql  # noqa: E402

ROUNDS = 20


class Runner(MatchingFixtures):
    def __init__(self):
        self.app = create_app()
        self.app.config.update(TESTING=True)
        self.failures = []

    def client_for(self, user_id):
        client = self.app.test_client()
        with client.session_transaction() as session:
            session["user_id"] = user_id
            session["csrf_token"] = "test-token"
        return client

    def at_the_same_time(self, calls):
        """Start every (client, path, data) POST at the same moment and wait for all of them."""
        barrier = threading.Barrier(len(calls))
        codes = [None] * len(calls)

        def run(index, client, path, data):
            barrier.wait()
            codes[index] = client.post(path, data={"csrf_token": "test-token", **data}).status_code

        threads = [threading.Thread(target=run, args=(i, *call)) for i, call in enumerate(calls)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return codes

    def check(self, condition, message):
        if not condition:
            self.failures.append(message)

    # 1 ────────────────────────────────────────────────────────────────────────────────────
    def double_accept(self):
        print(f"1   double accept: {ROUNDS} rounds, application and invitation of one pair accepted together")
        winners = {"application": 0, "invitation": 0}
        for _ in range(ROUNDS):
            campaign = self.create_campaign(self.brand_id, budget=5000)      # fresh budget every round
            creator = self.create_creator("Race creator")
            application_id = self.create_application(creator, fee=500, campaign_id=campaign)
            invitation_id = self.create_invitation(creator, fee=600, campaign_id=campaign)
            codes = self.at_the_same_time([
                (self.client_for(self.brand_id), f"/applications/{application_id}/accept", {"seen_fee": "500"}),
                (self.client_for(creator), f"/invitations/{invitation_id}/accept", {"seen_fee": "600"}),
            ])
            self.check(all(code == 302 for code in codes), f"unexpected status codes {codes}")
            collaborations = sql("SELECT application_id, invitation_id FROM collaborations "
                                 "WHERE campaign_id = %s AND creator_id = %s", (campaign, creator), fetch="all")
            states = sql("""SELECT (SELECT status FROM applications WHERE application_id = %s) AS a,
                                   (SELECT status FROM invitations WHERE invitation_id = %s) AS i""",
                         (application_id, invitation_id))
            self.check(len(collaborations) == 1, f"pair has {len(collaborations)} collaborations")
            self.check(sorted((states["a"], states["i"])) in (["accepted", "cancelled"], ["cancelled", "accepted"]),
                       f"statuses after the race: {states}")
            winners["application" if states["a"] == "accepted" else "invitation"] += 1
        print(f"    one collaboration per pair in every round; winners: {winners}")

    # 2 ────────────────────────────────────────────────────────────────────────────────────
    def budget_race(self):
        print(f"2   budget race: {ROUNDS} rounds, 5 accepts of 1500.00 at once on a budget of 5000.00")
        accepted_counts = set()
        for _ in range(ROUNDS):
            campaign = self.create_campaign(self.brand_id, budget=5000)
            applications = [self.create_application(self.create_creator("Budget creator"), fee=1500,
                                                    campaign_id=campaign) for _ in range(5)]
            self.at_the_same_time([(self.client_for(self.brand_id), f"/applications/{a}/accept",
                                    {"seen_fee": "1500"}) for a in applications])
            committed = sql("SELECT COALESCE(SUM(agreed_fee), 0) AS s, count(*) AS n FROM collaborations "
                            "WHERE campaign_id = %s AND status <> 'cancelled'", (campaign,))
            self.check(committed["s"] <= Decimal("5000"), f"committed {committed['s']} exceeds the budget")
            accepted_counts.add(committed["n"])
        print(f"    collaborations per round: {sorted(accepted_counts)} (expected [3]); budget never exceeded")
        self.check(accepted_counts == {3}, f"expected exactly 3 accepts per round, got {accepted_counts}")

    # 3 ────────────────────────────────────────────────────────────────────────────────────
    def apply_versus_close(self):
        print(f"3   apply vs close: {ROUNDS} rounds, a creator applies while the brand closes the campaign")
        outcomes = {"applied before close (then cancelled)": 0, "refused (campaign closed)": 0}
        for _ in range(ROUNDS):
            campaign = self.create_campaign(self.brand_id, budget=5000)
            creator = self.create_creator("Late creator")
            self.at_the_same_time([
                (self.client_for(creator), f"/campaigns/{campaign}/apply", {"fee": "300"}),
                (self.client_for(self.brand_id), f"/brands/campaigns/{campaign}/close", {}),
            ])
            rows = sql("SELECT status FROM applications WHERE campaign_id = %s", (campaign,), fetch="all")
            status = sql("SELECT status FROM campaigns WHERE campaign_id = %s", (campaign,))["status"]
            self.check(status == "closed", f"campaign is {status}")
            self.check(all(r["status"] != "pending" for r in rows), f"pending application on a closed campaign: {rows}")
            outcomes["applied before close (then cancelled)" if rows else "refused (campaign closed)"] += 1
        print(f"    no pending application on a closed campaign; outcomes: {outcomes}")


def main():
    name = sql("SELECT current_database() AS name")["name"]
    if "test" not in name.lower():
        sys.exit("Use a dedicated test database (its name must contain 'test').")
    runner = Runner()
    runner.make_fixtures()
    try:
        runner.double_accept()
        runner.budget_race()
        runner.apply_versus_close()
    finally:
        runner.drop_fixtures()
    if runner.failures:
        print("\nNFR-05 concurrency FAILED:")
        for failure in runner.failures[:20]:
            print("   ", failure)
        return 1
    print("\nNFR-05 concurrency PASSED: every race ended in a consistent state.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
