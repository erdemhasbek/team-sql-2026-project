"""CRUD smoke test for db/queries/deliverables_repository.py (owner: Alperen Sağlam).

Runs every repository function against the seeded development database inside one
transaction and rolls it back at the end, so the data is left unchanged.

    DATABASE_URL=postgresql://postgres:PASSWORD@localhost:5432/teamsql python db/tests/deliverables_crud_smoke.py
    (PowerShell: $env:DATABASE_URL = "..." ; python db/tests/deliverables_crud_smoke.py)
"""
import os
import sys
from datetime import timedelta
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "queries"))
import deliverables_repository as repo  # noqa: E402

results = []


def check(label, condition):
    results.append((label, bool(condition)))
    print(f"{'PASS' if condition else 'FAIL'}  {label}")


def rejected(call):
    """The field name if the call raises MetricRejected, else None."""
    try:
        call()
    except repo.MetricRejected as err:
        return err.field
    return None


def main():
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    if not os.environ.get("DATABASE_URL"):
        raise SystemExit("Set DATABASE_URL to the seeded database (see README).")
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row,
                         options="-c TimeZone=Europe/Istanbul") as conn:
        today = repo.today(conn)
        # An active collaboration whose brand and creator accounts are both active
        co = conn.execute(
            """SELECT co.collaboration_id, ca.brand_id, co.creator_id
               FROM collaborations co
               JOIN campaigns ca ON ca.campaign_id = co.campaign_id
               JOIN users ub ON ub.user_id = ca.brand_id   AND ub.status = 'active'
               JOIN users uc ON uc.user_id = co.creator_id AND uc.status = 'active'
               WHERE co.status = 'active'
               ORDER BY co.collaboration_id LIMIT 1""").fetchone()
        brand, creator, collab = co["brand_id"], co["creator_id"], co["collaboration_id"]
        other_brand = conn.execute("SELECT brand_id FROM brands WHERE brand_id <> %s LIMIT 1",
                                   (brand,)).fetchone()["brand_id"]
        print(f"collaboration {collab}: brand {brand}, creator {creator}\n")

        # C / R / U / D on deliverables
        d = repo.create_deliverable(conn, brand, collab, "Smoke test reel", "30 s reel", today + timedelta(days=5))
        check("Brand creates a deliverable", d)
        did = d["deliverable_id"]
        check("Another brand cannot create one on this collaboration",
              repo.create_deliverable(conn, other_brand, collab, "X", None, today) is None)
        check("A due date in the past is refused",
              repo.create_deliverable(conn, brand, collab, "Late", None, today - timedelta(days=1)) is None)
        check("It is listed on the collaboration page",
              any(r["deliverable_id"] == did for r in repo.list_collaboration_deliverables(conn, collab)))
        check("Brand and creator see it in their lists, another brand does not",
              any(r["deliverable_id"] == did for r in repo.list_deliverables(conn, "brand", brand, "pending", 1)
                  + repo.list_deliverables(conn, "brand", brand, "pending", 2)) and
              any(r["deliverable_id"] == did for r in repo.list_deliverables(conn, "creator", creator, "pending")) and
              not any(r["deliverable_id"] == did for r in repo.list_deliverables(conn, "brand", other_brand)))
        check("Lists have at most 20 rows (NFR-06)", len(repo.list_deliverables(conn, "admin", 0)) == repo.PAGE_SIZE)
        check("Brand edits the pending deliverable",
              repo.update_deliverable(conn, brand, did, "Smoke test reel v2", None, today + timedelta(days=6)))

        # Workflow: submit -> revision -> resubmit -> approve
        check("Brand cannot approve before submission", repo.approve_deliverable(conn, brand, did) is None)
        check("Brand cannot submit content", repo.submit_deliverable(conn, brand, did, "https://x.example/p") is None)
        check("Creator submits content", repo.submit_deliverable(conn, creator, did, "https://social.example.com/p/1"))
        check("Submitted deliverable can no longer be edited",
              repo.update_deliverable(conn, brand, did, "X", None, today + timedelta(days=9)) is None)
        check("Submitted deliverable can no longer be deleted", repo.delete_deliverable(conn, brand, did) is None)
        check("Another brand cannot request a revision",
              repo.request_revision(conn, other_brand, did, "no") is None)
        check("Brand requests a revision (2 statements, 1 transaction)",
              repo.request_revision(conn, brand, did, "Please show the logo in the first 3 seconds"))
        check("Revision history has 1 round", [r["round"] for r in repo.list_revisions(conn, did)] == [1])
        check("Creator resubmits", repo.submit_deliverable(conn, creator, did, "https://social.example.com/p/2"))
        check("Brand approves", repo.approve_deliverable(conn, brand, did))
        check("Approved is final: no revision request",
              repo.request_revision(conn, brand, did, "too late") is None and len(repo.list_revisions(conn, did)) == 1)

        # performance_metrics
        m = repo.add_metric(conn, creator, did, today, 1200, 90, 14, 33)
        check("Creator adds a metric snapshot for the approved deliverable", m)
        check("Brand cannot add metrics", repo.add_metric(conn, brand, did, today, 1, 1, 1, 1) is None)
        check("Second snapshot on the same day is refused",
              rejected(lambda: repo.add_metric(conn, creator, did, today, 1300, 90, 14, 33)) == "measured_on")
        check("Snapshot before the approval day is refused",
              rejected(lambda: repo.add_metric(conn, creator, did, today - timedelta(days=30), 1, 1, 1, 1)) == "measured_on")
        check("Snapshot in the future is refused",
              rejected(lambda: repo.add_metric(conn, creator, did, today + timedelta(days=1), 2000, 90, 14, 33)) == "measured_on")
        mid = m["performance_metric_id"]
        check("Creator updates the snapshot", repo.update_metric(conn, creator, mid, 1500, 110, 15, 40))
        check("Brand cannot update it", repo.update_metric(conn, brand, mid, 1, 1, 1, 1) is None)
        check("Brand reads the updated snapshot", repo.list_metrics(conn, did)[0]["views"] == 1500)
        check("Creator deletes the snapshot", repo.delete_metric(conn, creator, mid))

        # Running totals of a seeded deliverable with several snapshots never go down
        series = conn.execute(
            """SELECT pm.deliverable_id, co.creator_id, MAX(pm.measured_on) AS last_day, MAX(pm.views) AS max_views
               FROM performance_metrics pm
               JOIN deliverables d    ON d.deliverable_id = pm.deliverable_id
               JOIN collaborations co ON co.collaboration_id = d.collaboration_id
               JOIN users u           ON u.user_id = co.creator_id AND u.status = 'active'
               GROUP BY pm.deliverable_id, co.creator_id
               HAVING COUNT(*) >= 2 AND MAX(pm.measured_on) < CURRENT_DATE
               ORDER BY pm.deliverable_id LIMIT 1""").fetchone()
        check("A later snapshot with fewer views than the last one is refused",
              rejected(lambda: repo.add_metric(conn, series["creator_id"], series["deliverable_id"], today,
                                               series["max_views"] - 1, 0, 0, 0)) == "views")

        # A pending deliverable can be deleted
        d2 = repo.create_deliverable(conn, brand, collab, "To delete", None, today)
        check("Brand deletes a pending deliverable", repo.delete_deliverable(conn, brand, d2["deliverable_id"]))

        # Complex queries Q-06 and Q-07
        q07 = repo.overdue_deliverables(conn, 21)
        check("Q-07 overdue deliverables: at most 20 rows, all overdue and waiting for the creator",
              len(q07) <= repo.PAGE_SIZE and all(r["days_overdue"] > 0 and r["status"] != "submitted" for r in q07))
        top = conn.execute(
            """SELECT ca.campaign_id, ca.brand_id
               FROM campaigns ca
               JOIN collaborations co      ON co.campaign_id = ca.campaign_id
               JOIN deliverables d         ON d.collaboration_id = co.collaboration_id
               JOIN performance_metrics pm ON pm.deliverable_id = d.deliverable_id
               GROUP BY ca.campaign_id
               ORDER BY COUNT(DISTINCT co.creator_id) DESC, ca.campaign_id LIMIT 1""").fetchone()
        q06 = repo.above_average_engagement(conn, top["brand_id"], top["campaign_id"])
        rate = repo.campaign_engagement(conn, top["brand_id"], top["campaign_id"])["campaign_rate"]
        check(f"Q-06 on campaign {top['campaign_id']}: every listed creator is above the campaign rate {rate} %",
              q06 and all(r["engagement_rate"] >= rate for r in q06))
        check("Q-06 returns nothing for another brand",
              repo.above_average_engagement(conn, top["brand_id"] + 1, top["campaign_id"]) == [])

        conn.rollback()   # leave the shared data unchanged

    passed = sum(ok for _, ok in results)
    print(f"\n{passed}/{len(results)} checks passed (all changes rolled back)")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
