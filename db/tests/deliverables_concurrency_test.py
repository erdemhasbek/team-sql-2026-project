"""Concurrency test for deliverables and performance metrics (owner: Alperen Sağlam).

What happens when two requests change the same deliverable at the same moment?
Each scenario opens two database connections and runs them step by step with a thread, so the
interleaving is the same on every run:

  1  "Approve" and "request revision" on the same submission (FR-12).
     Transaction A changes the row and has not committed yet; B tries the other action and has to
     wait for A's row lock. After A commits, B's guarded UPDATE re-checks "status = 'submitted'"
     on the new row version, matches nothing, and B changes nothing (no orphan revision row).
     Run in both orders.
  2  Two metric snapshots for different days of the same deliverable (FR-14 running totals).
     2a WITHOUT the deliverable lock (control): both check their neighbours before either inserts,
        so the stored series goes down (the race is real and the test can detect it).
     2b WITH repository.add_metric (SELECT ... FOR NO KEY UPDATE on the deliverable): the second
        request waits, then sees the first snapshot and is refused.

Run against the dedicated test database used by the Flask tests (schema.sql only, no seed needed):
    $env:TEST_DATABASE_URL = "postgresql://postgres:PASSWORD@localhost:5432/teamsql_test"
    python db/tests/deliverables_concurrency_test.py
Exit code 0 = all scenarios behave as described. Every test row is deleted again.
"""
import os
import sys
import threading
import time
import uuid
from datetime import timedelta
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "postgresql:///teamsql_test")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "queries"))
import deliverables_repository as repo  # noqa: E402

WAIT = 0.5          # seconds B is given to run into A's lock
results = []


def connect(**kwargs):
    return psycopg.connect(TEST_DATABASE_URL, row_factory=dict_row, options="-c TimeZone=Europe/Istanbul", **kwargs)


def check(label, condition):
    results.append(bool(condition))
    print(f"    {'PASS' if condition else 'FAIL'}  {label}")


class Fixture:
    """One brand, one creator, one campaign, one active collaboration."""

    def __init__(self):
        with connect(autocommit=True) as conn:
            if "test" not in conn.execute("SELECT current_database() AS d").fetchone()["d"].lower():
                raise SystemExit("Use a dedicated test database (its name must contain 'test').")
            tag = uuid.uuid4().hex[:10]
            self.today = repo.today(conn)
            self.brand_id = conn.execute(
                "INSERT INTO users (email, password_hash, role) VALUES (%s, 'x', 'brand') RETURNING user_id",
                (f"alperen-race-brand-{tag}@example.invalid",)).fetchone()["user_id"]
            conn.execute("INSERT INTO brands (brand_id, company_name, industry) VALUES (%s, %s, 'Testing')",
                         (self.brand_id, f"Race brand {tag}"))
            self.creator_id = conn.execute(
                "INSERT INTO users (email, password_hash, role) VALUES (%s, 'x', 'creator') RETURNING user_id",
                (f"alperen-race-creator-{tag}@example.invalid",)).fetchone()["user_id"]
            conn.execute("INSERT INTO creators (creator_id, display_name, main_platform) VALUES (%s, 'Race creator', 'youtube')",
                         (self.creator_id,))
            self.niche_id = conn.execute("INSERT INTO niches (name) VALUES (%s) RETURNING niche_id",
                                         (f"Race {tag}",)).fetchone()["niche_id"]
            self.campaign_id = conn.execute(
                """INSERT INTO campaigns (brand_id, niche_id, title, requirements, budget, start_date, end_date)
                   VALUES (%s, %s, 'Race campaign', 'Test', 5000, %s, %s) RETURNING campaign_id""",
                (self.brand_id, self.niche_id, self.today, self.today + timedelta(days=30))).fetchone()["campaign_id"]
            application_id = conn.execute(
                """INSERT INTO applications (campaign_id, creator_id, proposed_fee, status, resolved_at)
                   VALUES (%s, %s, 1000, 'accepted', now()) RETURNING application_id""",
                (self.campaign_id, self.creator_id)).fetchone()["application_id"]
            self.collaboration_id = conn.execute(
                """INSERT INTO collaborations (campaign_id, creator_id, application_id, agreed_fee)
                   VALUES (%s, %s, %s, 1000) RETURNING collaboration_id""",
                (self.campaign_id, self.creator_id, application_id)).fetchone()["collaboration_id"]

    def deliverable(self, status):
        with connect(autocommit=True) as conn:
            return conn.execute(
                """INSERT INTO deliverables (collaboration_id, title, due_date, content_url, status,
                                             submitted_at, approved_at)
                   VALUES (%(co)s, 'Race video', %(due)s, 'https://race.example/v', %(status)s,
                           now() - interval '11 days',
                           CASE WHEN %(approved)s THEN now() - interval '10 days' END)
                   RETURNING deliverable_id""",
                {"co": self.collaboration_id, "due": self.today + timedelta(days=5), "status": status,
                 "approved": status == "approved"}).fetchone()["deliverable_id"]

    def row(self, query, params):
        with connect(autocommit=True) as conn:
            return conn.execute(query, params).fetchall()

    def cleanup(self):
        with connect() as conn:
            conn.execute("SET session_replication_role = replica")   # cleanup: skip the guard triggers of schema.sql
            conn.execute("""DELETE FROM performance_metrics pm USING deliverables d
                            WHERE pm.deliverable_id = d.deliverable_id AND d.collaboration_id = %s""",
                         (self.collaboration_id,))
            conn.execute("""DELETE FROM revision_requests r USING deliverables d
                            WHERE r.deliverable_id = d.deliverable_id AND d.collaboration_id = %s""",
                         (self.collaboration_id,))   # replica mode skips ON DELETE CASCADE
            conn.execute("DELETE FROM deliverables WHERE collaboration_id = %s", (self.collaboration_id,))
            conn.execute("DELETE FROM collaborations WHERE collaboration_id = %s", (self.collaboration_id,))
            conn.execute("DELETE FROM applications WHERE campaign_id = %s", (self.campaign_id,))
            conn.execute("DELETE FROM campaigns WHERE campaign_id = %s", (self.campaign_id,))
            conn.execute("DELETE FROM creators WHERE creator_id = %s", (self.creator_id,))
            conn.execute("DELETE FROM brands WHERE brand_id = %s", (self.brand_id,))
            conn.execute("DELETE FROM users WHERE user_id IN (%s, %s)", (self.brand_id, self.creator_id))
            conn.execute("DELETE FROM niches WHERE niche_id = %s", (self.niche_id,))


def run_second_while_first_holds_lock(first, second):
    """A runs `first` in an open transaction; B runs `second` in a thread and must wait for A.
    Returns (result of A, result or exception of B, whether B was blocked)."""
    outcome = {}
    with connect() as conn_a, connect() as conn_b:
        # Open A's transaction first: the repository's "with conn.transaction()" then becomes a
        # savepoint inside it, so A keeps its locks until conn_a.commit() below (a request in the
        # app holds them until its transaction block ends in the same way).
        conn_a.execute("SELECT 1")
        result_a = first(conn_a)                                  # A: done, not committed

        def b():
            try:
                outcome["value"] = second(conn_b)
                conn_b.commit()
            except Exception as err:                              # noqa: BLE001 - reported to the caller
                conn_b.rollback()
                outcome["value"] = err

        thread = threading.Thread(target=b)
        thread.start()
        time.sleep(WAIT)
        blocked = thread.is_alive()                               # B is waiting for A's row lock
        conn_a.commit()
        thread.join(10)
    return result_a, outcome.get("value"), blocked


def scenario_review_race(fx):
    print("\n1  Approve and request revision on the same submission at the same time")
    for first_name, first, second_name, second, expected in (
            ("approve", lambda c, d: repo.approve_deliverable(c, fx.brand_id, d),
             "request revision", lambda c, d: repo.request_revision(c, fx.brand_id, d, "Change the intro"),
             "approved"),
            ("request revision", lambda c, d: repo.request_revision(c, fx.brand_id, d, "Change the intro"),
             "approve", lambda c, d: repo.approve_deliverable(c, fx.brand_id, d),
             "revision_requested")):
        did = fx.deliverable("submitted")
        result_a, result_b, blocked = run_second_while_first_holds_lock(
            lambda c: first(c, did), lambda c: second(c, did))
        status = fx.row("SELECT status FROM deliverables WHERE deliverable_id = %s", (did,))[0]["status"]
        rounds = len(fx.row("SELECT 1 FROM revision_requests WHERE deliverable_id = %s", (did,)))
        print(f"  A = {first_name}, B = {second_name}")
        check("B had to wait for A's row lock", blocked)
        check(f"A succeeded, B changed nothing (B returned {result_b!r})", result_a and result_b is None)
        check(f"final status is '{expected}' (got '{status}')", status == expected)
        check(f"revision rows match the final state ({rounds})", rounds == (1 if expected == "revision_requested" else 0))


def scenario_metric_order(fx):
    print("\n2  Two snapshots for different days of the same deliverable at the same time")
    day = lambda n: fx.today - timedelta(days=n)                  # noqa: E731
    values = lambda views: {"views": views, "likes": 0, "comments": 0, "clicks": 0}   # noqa: E731

    # 2a the neighbour check without the application's lock (add_metric without FOR NO KEY UPDATE): both checks
    #    pass; since Milestone 4 the guard trigger trg_guard_metric of schema.sql refuses the second insert
    did = fx.deliverable("approved")
    fx.row("INSERT INTO performance_metrics (deliverable_id, measured_on, views) VALUES (%s, %s, 1000) RETURNING 1",
           (did, day(5)))
    outcomes = []
    with connect() as conn_a, connect() as conn_b:
        for conn, (n, views) in ((conn_a, (2, 3000)), (conn_b, (3, 4000))):          # both check first ...
            repo._check_running_totals(conn, did, day(n), values(views))
        for conn, (n, views) in ((conn_a, (2, 3000)), (conn_b, (3, 4000))):          # ... then both insert
            try:
                conn.execute("INSERT INTO performance_metrics (deliverable_id, measured_on, views, likes, comments, "
                             "clicks) VALUES (%(deliverable_id)s, %(measured_on)s, %(views)s, %(likes)s, %(comments)s, "
                             "%(clicks)s)", {"deliverable_id": did, "measured_on": day(n), **values(views)})
                conn.commit()
                outcomes.append("stored")
            except psycopg.errors.RaiseException:
                conn.rollback()
                outcomes.append("refused by the trigger")
    series = [r["views"] for r in fx.row(
        "SELECT views FROM performance_metrics WHERE deliverable_id = %s ORDER BY measured_on", (did,))]
    print(f"  2a without the application's lock: A {outcomes[0]}, B {outcomes[1]}; stored views by day {series}")
    check("the database trigger keeps the series from going down", series == [1000, 3000])

    # 2b the repository function with the lock
    did = fx.deliverable("approved")
    fx.row("INSERT INTO performance_metrics (deliverable_id, measured_on, views) VALUES (%s, %s, 1000) RETURNING 1",
           (did, day(5)))
    result_a, result_b, blocked = run_second_while_first_holds_lock(
        lambda c: repo.add_metric(c, fx.creator_id, did, day(2), **values(3000)),
        lambda c: repo.add_metric(c, fx.creator_id, did, day(3), **values(4000)))
    series = [r["views"] for r in fx.row(
        "SELECT views FROM performance_metrics WHERE deliverable_id = %s ORDER BY measured_on", (did,))]
    print(f"  2b with add_metric: stored views by day {series}; B: {result_b}")
    check("B had to wait for A's lock on the deliverable", blocked)
    check("A was stored, B was refused on the views field",
          result_a and isinstance(result_b, repo.MetricRejected) and result_b.field == "views")
    check("the stored series never goes down", series == sorted(series) == [1000, 3000])


def main():
    fx = Fixture()
    try:
        scenario_review_race(fx)
        scenario_metric_order(fx)
    finally:
        fx.cleanup()
    print(f"\n{sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
