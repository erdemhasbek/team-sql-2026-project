"""CRUD smoke test for db/queries/deliverables_repository.py (owner: Alperen Sağlam).

Runs every repository function against the seeded development database inside one
transaction and rolls it back at the end, so the data is left unchanged.

    DATABASE_URL=postgresql:///teamsql_dev python db/tests/deliverables_crud_smoke.py
"""
import os
import sys
from datetime import date, timedelta
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "queries"))
import deliverables_repository as repo  # noqa: E402

results = []


def check(label, condition):
    results.append((label, bool(condition)))
    print(f"{'PASS' if condition else 'FAIL'}  {label}")


def main():
    with psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row) as conn:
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
        d = repo.create_deliverable(conn, brand, collab, "Smoke test reel", "30 s reel", date.today() + timedelta(days=5))
        check("Brand creates a deliverable", d)
        did = d["deliverable_id"]
        check("Another brand cannot create one on this collaboration",
              repo.create_deliverable(conn, other_brand, collab, "X", None, date.today()) is None)
        check("Both parties can list it",
              any(r["deliverable_id"] == did for r in repo.list_deliverables(conn, brand, collab)) and
              any(r["deliverable_id"] == did for r in repo.list_deliverables(conn, creator, collab)))
        check("A stranger sees nothing", repo.list_deliverables(conn, other_brand, collab) == [])
        check("Brand edits the pending deliverable",
              repo.update_deliverable(conn, brand, did, "Smoke test reel v2", None, date.today() + timedelta(days=6)))

        # Workflow: submit -> revision -> resubmit -> approve
        check("Brand cannot approve before submission", repo.approve_deliverable(conn, brand, did) is None)
        check("Creator submits content", repo.submit_deliverable(conn, creator, did, "https://social.example.com/p/1"))
        check("Submitted deliverable can no longer be deleted", repo.delete_deliverable(conn, brand, did) is None)
        check("Brand requests a revision (2 statements, 1 transaction)",
              repo.request_revision(conn, brand, did, "Please show the logo in the first 3 seconds"))
        check("Revision history has 1 round", len(repo.list_revisions(conn, creator, did)) == 1)
        check("Creator resubmits", repo.submit_deliverable(conn, creator, did, "https://social.example.com/p/2"))
        check("Brand approves", repo.approve_deliverable(conn, brand, did))
        check("Approved is final: no revision request",
              repo.request_revision(conn, brand, did, "too late") is None)

        # performance_metrics
        m = repo.add_metric(conn, creator, did, date.today(), 1200, 90, 14, 33)
        check("Creator adds a metric snapshot for the approved deliverable", m)
        check("Brand cannot add metrics", repo.add_metric(conn, brand, did, date.today(), 1, 1, 1, 1) is None)
        check("Snapshot before approval date is refused",
              repo.add_metric(conn, creator, did, date.today() - timedelta(days=30), 1, 1, 1, 1) is None)
        mid = m["performance_metric_id"]
        check("Creator updates the snapshot", repo.update_metric(conn, creator, mid, 1500, 110, 15, 40))
        check("Brand reads the updated snapshot", repo.list_metrics(conn, brand, did)[0]["views"] == 1500)
        check("Creator deletes the snapshot", repo.delete_metric(conn, creator, mid))

        # A pending deliverable can be deleted
        d2 = repo.create_deliverable(conn, brand, collab, "To delete", None, date.today())
        check("Brand deletes a pending deliverable", repo.delete_deliverable(conn, brand, d2["deliverable_id"]))

        # Complex queries Q-06 and Q-07 run without error
        check("Q-07 overdue deliverables runs", isinstance(repo.overdue_deliverables(conn, 21), list))
        check("Q-06 above-average engagement runs", isinstance(repo.above_average_engagement(conn, 7, 961), list))

        conn.rollback()   # leave the shared data unchanged

    passed = sum(ok for _, ok in results)
    print(f"\n{passed}/{len(results)} checks passed (all changes rolled back)")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
