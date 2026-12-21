"""NFR-08 concurrent-request test for payments (owner: Emir Selim İslam).

NFR-08: "Recording or updating a payment runs in one transaction with a row lock on the related
collaboration, so two concurrent payment requests can never make paid plus pending amounts exceed the
agreed fee; verified with a concurrent-request test."

Part 1 runs two database transactions step by step:
  1a  WITHOUT the application's row lock: both read the same sum before either inserts. Before Milestone 4
      the fee was exceeded here (the race is real); now the guard trigger trg_guard_payment_cap of
      schema.sql locks the collaboration itself and refuses the second insert.
  1b  WITH SELECT ... FOR UPDATE (what record_payment does): the second transaction waits for the
      first, then reads the new sum and refuses.
Part 2 sends many simultaneous POST /collaborations/<id>/payments requests through the Flask app.

Run against the same dedicated test database as the Flask tests (schema.sql only, no seed needed):
    $env:TEST_DATABASE_URL = "postgresql://postgres:PASSWORD@localhost:5432/teamsql_emir_test"
    python db/tests/payment_concurrency_test.py
Exit code 0 = NFR-08 holds. Only pending payments are created, and every test row is deleted again.
"""
import os
import sys
import threading
import time
import uuid
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[2]
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "postgresql:///teamsql_emir_test")
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ.setdefault("SECRET_KEY", "payment-concurrency-test-secret")
sys.path.insert(0, str(ROOT))

ROUNDS = 20                 # Flask part: rounds
THREADS = 10                # simultaneous requests per round
AMOUNT = Decimal("250.00")  # each request; 4 x 250 = the whole fee
FEE = Decimal("1000.00")


def connect(**kwargs):
    return psycopg.connect(TEST_DATABASE_URL, row_factory=dict_row, **kwargs)


class Fixture:
    """One brand, one creator, one campaign; collaborations are added per scenario."""

    def __init__(self):
        with connect(autocommit=True) as conn:
            if "test" not in conn.execute("SELECT current_database() AS d").fetchone()["d"].lower():
                raise SystemExit("Use a dedicated test database (its name must contain 'test').")
            tag = uuid.uuid4().hex[:10]
            self.brand_id = conn.execute(
                "INSERT INTO users (email, password_hash, role) VALUES (%s, 'x', 'brand') RETURNING user_id",
                (f"nfr08-brand-{tag}@example.invalid",)).fetchone()["user_id"]
            conn.execute("INSERT INTO brands (brand_id, company_name, industry) VALUES (%s, %s, 'Testing')",
                         (self.brand_id, f"NFR-08 brand {tag}"))
            self.creator_ids = []
            self.niche_id = conn.execute("INSERT INTO niches (name) VALUES (%s) RETURNING niche_id",
                                         (f"nfr08 {tag}",)).fetchone()["niche_id"]
            self.campaign_id = conn.execute(
                """INSERT INTO campaigns (brand_id, niche_id, title, requirements, budget, start_date, end_date)
                   VALUES (%s, %s, 'NFR-08 test', 'Test', 100000, %s, %s) RETURNING campaign_id""",
                (self.brand_id, self.niche_id, date.today(), date.today() + timedelta(days=30))).fetchone()["campaign_id"]

    def new_collaboration(self, pending=Decimal("0")):
        with connect(autocommit=True) as conn:
            creator_id = conn.execute(
                "INSERT INTO users (email, password_hash, role) VALUES (%s, 'x', 'creator') RETURNING user_id",
                (f"nfr08-creator-{uuid.uuid4().hex}@example.invalid",)).fetchone()["user_id"]
            conn.execute("INSERT INTO creators (creator_id, display_name, main_platform) VALUES (%s, 'NFR-08', 'x')",
                         (creator_id,))
            self.creator_ids.append(creator_id)
            application_id = conn.execute(
                """INSERT INTO applications (campaign_id, creator_id, proposed_fee, status, resolved_at)
                   VALUES (%s, %s, %s, 'accepted', now()) RETURNING application_id""",
                (self.campaign_id, creator_id, FEE)).fetchone()["application_id"]
            collaboration_id = conn.execute(
                """INSERT INTO collaborations (campaign_id, creator_id, application_id, agreed_fee)
                   VALUES (%s, %s, %s, %s) RETURNING collaboration_id""",
                (self.campaign_id, creator_id, application_id, FEE)).fetchone()["collaboration_id"]
            if pending:
                conn.execute("INSERT INTO payments (collaboration_id, amount) VALUES (%s, %s)",
                             (collaboration_id, pending))
        return collaboration_id

    def used(self, collaboration_id):
        with connect() as conn:
            return conn.execute("""SELECT COALESCE(SUM(amount), 0) AS used FROM payments
                                   WHERE collaboration_id = %s AND status IN ('paid', 'pending')""",
                                (collaboration_id,)).fetchone()["used"]

    def clean(self):
        with connect(autocommit=True) as conn:
            conn.execute("SET session_replication_role = replica")   # cleanup: skip the guard triggers of schema.sql
            conn.execute("""DELETE FROM payments p USING collaborations co
                            WHERE p.collaboration_id = co.collaboration_id AND co.campaign_id = %s""",
                         (self.campaign_id,))
            conn.execute("DELETE FROM collaborations WHERE campaign_id = %s", (self.campaign_id,))
            conn.execute("DELETE FROM applications WHERE campaign_id = %s", (self.campaign_id,))
            conn.execute("DELETE FROM campaigns WHERE campaign_id = %s", (self.campaign_id,))
            conn.execute("DELETE FROM creators WHERE creator_id = ANY(%s)", (self.creator_ids,))
            conn.execute("DELETE FROM brands WHERE brand_id = %s", (self.brand_id,))
            conn.execute("DELETE FROM users WHERE user_id = ANY(%s)", (self.creator_ids + [self.brand_id],))
            conn.execute("DELETE FROM niches WHERE niche_id = %s", (self.niche_id,))


SUM_SQL = """SELECT COALESCE(SUM(amount), 0) AS used FROM payments
             WHERE collaboration_id = %s AND status IN ('paid', 'pending')"""


def part1_without_lock(fx):
    """Check-then-insert with no lock in the application. Both read 700, both try to insert 300;
    the guard trigger refuses the second insert. Returns (paid + pending, outcomes)."""
    collaboration_id = fx.new_collaboration(pending=Decimal("700"))
    a, b = connect(), connect()
    outcomes = []
    try:
        used_a = a.execute(SUM_SQL, (collaboration_id,)).fetchone()["used"]       # A reads 700
        used_b = b.execute(SUM_SQL, (collaboration_id,)).fetchone()["used"]       # B reads 700 too
        for conn, used in ((a, used_a), (b, used_b)):
            if used + Decimal("300") <= FEE:                                      # both checks pass
                try:
                    conn.execute("INSERT INTO payments (collaboration_id, amount) VALUES (%s, 300)",
                                 (collaboration_id,))
                    conn.commit()
                    outcomes.append("inserted")
                except psycopg.errors.RaiseException:
                    conn.rollback()
                    outcomes.append("refused by the trigger")
    finally:
        a.close()
        b.close()
    return fx.used(collaboration_id), outcomes


def part1_with_lock(fx):
    """The app's way: SELECT ... FOR UPDATE on the collaboration first. B must wait for A."""
    collaboration_id = fx.new_collaboration(pending=Decimal("700"))
    a, b = connect(), connect()
    result = {}

    def transaction_b():
        start = time.perf_counter()
        b.execute("SELECT agreed_fee FROM collaborations WHERE collaboration_id = %s FOR UPDATE", (collaboration_id,))
        result["waited"] = time.perf_counter() - start
        used = b.execute(SUM_SQL, (collaboration_id,)).fetchone()["used"]
        result["b_read"] = used
        if used + Decimal("300") <= FEE:
            b.execute("INSERT INTO payments (collaboration_id, amount) VALUES (%s, 300)", (collaboration_id,))
            result["b"] = "inserted"
        else:
            result["b"] = "refused"
        b.commit()

    try:
        a.execute("SELECT agreed_fee FROM collaborations WHERE collaboration_id = %s FOR UPDATE", (collaboration_id,))
        used_a = a.execute(SUM_SQL, (collaboration_id,)).fetchone()["used"]       # A reads 700
        thread = threading.Thread(target=transaction_b)
        thread.start()
        time.sleep(0.5)                                                          # B is now blocked on the lock
        blocked = thread.is_alive()
        if used_a + Decimal("300") <= FEE:
            a.execute("INSERT INTO payments (collaboration_id, amount) VALUES (%s, 300)", (collaboration_id,))
        a.commit()                                                               # releases the lock
        thread.join(10)
    finally:
        a.close()
        b.close()
    return fx.used(collaboration_id), blocked, result


def part2_flask(fx):
    """THREADS simultaneous POST /collaborations/<id>/payments per round, through the real route."""
    from app import create_app
    app = create_app()
    app.config.update(TESTING=True)
    rounds = []
    for _ in range(ROUNDS):
        collaboration_id = fx.new_collaboration()
        barrier = threading.Barrier(THREADS)
        statuses = []

        def one_request():
            client = app.test_client()
            with client.session_transaction() as session:
                session["user_id"] = fx.brand_id
                session["csrf_token"] = "t"
            barrier.wait()                                                       # all start together
            response = client.post(f"/collaborations/{collaboration_id}/payments",
                                   data={"csrf_token": "t", "amount": str(AMOUNT)})
            statuses.append(response.status_code)

        threads = [threading.Thread(target=one_request) for _ in range(THREADS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        accepted = statuses.count(302)                                           # 302 = recorded, 200 = refused
        rounds.append((accepted, fx.used(collaboration_id), len(statuses)))
    return rounds


def main():
    fx = Fixture()
    ok = True
    try:
        print("NFR-08 payment concurrency test  (agreed fee 1000.00)\n")
        total, outcomes = part1_without_lock(fx)
        print("1a  without the application's row lock: both transactions read 700.00 and both try to insert 300.00")
        print(f"    A {outcomes[0]}, B {outcomes[1]} -> paid + pending = {total}  {'OK' if total <= FEE else 'EXCEEDED'}")
        ok &= total <= FEE and outcomes == ["inserted", "refused by the trigger"]
        total, blocked, result = part1_with_lock(fx)
        print("1b  with SELECT ... FOR UPDATE (as in record_payment):")
        print(f"    second transaction blocked while the first held the lock: {blocked}")
        print(f"    it waited {result.get('waited', 0):.2f} s, then read {result.get('b_read')} and {result.get('b')}")
        print(f"    -> paid + pending = {total}  {'OK' if total <= FEE else 'EXCEEDED'}")
        ok &= blocked and total <= FEE and result.get("b") == "refused"

        rounds = part2_flask(fx)
        max_total = max(r[1] for r in rounds)
        accepted_counts = sorted({r[0] for r in rounds})
        print(f"\n2   Flask: {ROUNDS} rounds x {THREADS} simultaneous POST /collaborations/<id>/payments of {AMOUNT}")
        print(f"    requests answered: {sum(r[2] for r in rounds)} of {ROUNDS * THREADS}")
        print(f"    accepted per round: {accepted_counts} (expected [4]); highest paid + pending: {max_total}")
        ok &= all(r[1] <= FEE for r in rounds) and accepted_counts == [4] and all(r[2] == THREADS for r in rounds)
        if ok:
            print("\nNFR-08 PASSED: with the row lock, paid + pending never exceeded the agreed fee.")
        else:
            print("\nNFR-08 FAILED: the agreed fee was exceeded or a request did not finish.")
    finally:
        fx.clean()
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
