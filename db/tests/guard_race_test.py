"""Two users acting at the same moment (TeamSQL, Milestone 4) – deterministic race checks through the
real Flask routes. A second connection starts a competing write and keeps its transaction open, the
route runs in a thread, then the competing transaction commits; the final state is checked.
  R1  brand completes a collaboration while a new deliverable is added   -> never "completed" with it
  R2  creator cancels while the brand approves a submitted deliverable   -> never "cancelled" with it
  R3  brand accepts an application while the creator deletes it          -> a message, no error page
  R4  creator accepts an invitation while the brand deletes it           -> a message, no error page
Needs a SEEDED database whose name contains "test" (rows are changed):
    createdb teamsql_race_test
    psql -d teamsql_race_test -f schema.sql
    set DATABASE_URL to it and run: python seed.py
    TEST_DATABASE_URL=<same url> python db/tests/guard_race_test.py
"""
import os
import sys
import threading
import time

import psycopg

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
URL = os.environ.get("TEST_DATABASE_URL", "")
if not URL or "test" not in psycopg.conninfo.conninfo_to_dict(URL).get("dbname", "").lower():
    sys.exit("Set TEST_DATABASE_URL to a seeded database whose name contains 'test'.")
os.environ["DATABASE_URL"] = URL
os.environ.setdefault("SECRET_KEY", "race-check-secret-key-0123456789")
sys.path.insert(0, str(ROOT))
from app import create_app  # noqa: E402
import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location("dr", str(ROOT / "db" / "queries" / "deliverables_repository.py"))
dr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dr)

app = create_app()
app.config["TESTING"] = True


def q(conn, sql, params=None):
    return conn.execute(sql, params or {}).fetchone()


def post_as(user_id, path, data=None):
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = user_id
        s["csrf_token"] = "t"
    return c.post(path, data={"csrf_token": "t", **(data or {})})


def run_while_open(sql, params, route_call, wait=1.0):
    """competitor runs its statement and holds its transaction; the route runs in a thread; then commit."""
    other = psycopg.connect(URL)
    other.execute(sql, params)                       # transaction open, not committed
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("resp", route_call()))
    t.start()
    time.sleep(wait)
    try:
        other.commit()
        COMPETITOR.append("competitor committed")
    except psycopg.Error as e:
        COMPETITOR.append("competitor refused: " + (e.diag.message_primary or str(e)))
    other.close()
    t.join(30)
    return box.get("resp")


results = []
COMPETITOR = []
db = psycopg.connect(URL, autocommit=True)
db.row_factory = psycopg.rows.dict_row

# ── Race 1: brand completes a collaboration while the brand adds a new deliverable ──
co = q(db, """SELECT co.collaboration_id, ca.brand_id FROM collaborations co JOIN campaigns ca USING (campaign_id)
              JOIN users u ON u.user_id = ca.brand_id AND u.status = 'active'
              WHERE co.status = 'active' AND EXISTS (SELECT 1 FROM deliverables d WHERE d.collaboration_id =
              co.collaboration_id) ORDER BY 1 LIMIT 1""")
db.execute("""UPDATE deliverables SET status = 'submitted', content_url = 'https://e.example/1',
              submitted_at = now() - interval '1 hour'
              WHERE collaboration_id = %(c)s AND status IN ('pending', 'revision_requested')""", {"c": co["collaboration_id"]})
db.execute("""UPDATE deliverables SET status = 'approved', approved_at = now()
              WHERE collaboration_id = %(c)s AND status = 'submitted'""", {"c": co["collaboration_id"]})
resp = run_while_open(dr.CREATE_DELIVERABLE_SQL,
                      {"brand_id": co["brand_id"], "collaboration_id": co["collaboration_id"], "title": "late",
                       "description": None, "due_date": "2027-01-31"},
                      lambda: post_as(co["brand_id"], f"/collaborations/{co['collaboration_id']}/complete"))
st = q(db, """SELECT co.status, count(d.*) FILTER (WHERE d.status <> 'approved') AS not_approved
              FROM collaborations co LEFT JOIN deliverables d USING (collaboration_id)
              WHERE co.collaboration_id = %(c)s GROUP BY co.status""", {"c": co["collaboration_id"]})
results.append(("R1", "complete vs. new deliverable", f"HTTP {resp.status_code if resp else '—'}; collaboration {co['collaboration_id']}: {st['status']}, "
                f"{st['not_approved']} non-approved deliverable(s)",
                "VIOLATED" if st["status"] == "completed" and st["not_approved"] else "OK"))

# ── Race 2: creator cancels while the brand approves a submitted deliverable ──
d = q(db, """SELECT d.deliverable_id, co.collaboration_id, co.creator_id, ca.brand_id
             FROM deliverables d JOIN collaborations co USING (collaboration_id) JOIN campaigns ca USING (campaign_id)
             JOIN users ub ON ub.user_id = ca.brand_id AND ub.status = 'active'
             JOIN users uc ON uc.user_id = co.creator_id AND uc.status = 'active'
             WHERE d.status = 'submitted' AND co.status = 'active'
               AND NOT EXISTS (SELECT 1 FROM deliverables x WHERE x.collaboration_id = co.collaboration_id
                               AND x.status = 'approved') ORDER BY 1 LIMIT 1""")
resp2 = run_while_open(dr.APPROVE_DELIVERABLE_SQL, {"deliverable_id": d["deliverable_id"], "brand_id": d["brand_id"]},
                       lambda: post_as(d["creator_id"], f"/collaborations/{d['collaboration_id']}/cancel"))
st = q(db, """SELECT co.status, count(x.*) FILTER (WHERE x.status = 'approved') AS approved
              FROM collaborations co LEFT JOIN deliverables x USING (collaboration_id)
              WHERE co.collaboration_id = %(c)s GROUP BY co.status""", {"c": d["collaboration_id"]})
results.append(("R2", "cancel vs. approve", f"HTTP {resp2.status_code if resp2 else '—'}; collaboration {d['collaboration_id']}: {st['status']}, "
                f"{st['approved']} approved deliverable(s)",
                "VIOLATED" if st["status"] == "cancelled" and st["approved"] else "OK"))

# ── Race 3: brand accepts an application while the creator deletes it ──
a = q(db, """SELECT a.application_id, a.creator_id, a.proposed_fee, c.brand_id FROM applications a
             JOIN campaigns c USING (campaign_id) JOIN users ub ON ub.user_id = c.brand_id AND ub.status = 'active'
             JOIN users uc ON uc.user_id = a.creator_id AND uc.status = 'active'
             WHERE a.status = 'pending' AND c.status = 'open' AND c.end_date >= CURRENT_DATE ORDER BY 1 LIMIT 1""")
resp3 = run_while_open("DELETE FROM applications WHERE application_id = %(id)s AND status = 'pending'",
                       {"id": a["application_id"]},
                       lambda: post_as(a["brand_id"], f"/applications/{a['application_id']}/accept",
                                       {"seen_fee": str(a["proposed_fee"])}))
results.append(("R3", "accept vs. delete of the same application", f"HTTP {resp3.status_code if resp3 else '—'}",
                "ERROR PAGE" if resp3 is None or resp3.status_code >= 500 else "OK"))

# ── Race 4: creator accepts an invitation while the brand deletes it ──
i = q(db, """SELECT i.invitation_id, i.creator_id, i.offered_fee FROM invitations i JOIN campaigns c USING (campaign_id)
             JOIN users ub ON ub.user_id = c.brand_id AND ub.status = 'active'
             JOIN users uc ON uc.user_id = i.creator_id AND uc.status = 'active'
             WHERE i.status = 'pending' AND c.status = 'open' AND c.end_date >= CURRENT_DATE ORDER BY 1 LIMIT 1""")
resp4 = run_while_open("DELETE FROM invitations WHERE invitation_id = %(id)s AND status = 'pending'",
                       {"id": i["invitation_id"]},
                       lambda: post_as(i["creator_id"], f"/invitations/{i['invitation_id']}/accept",
                                       {"seen_fee": str(i["offered_fee"])}))
results.append(("R4", "accept vs. delete of the same invitation", f"HTTP {resp4.status_code if resp4 else '—'}",
                "ERROR PAGE" if resp4 is None or resp4.status_code >= 500 else "OK"))

for r, c in zip(results, COMPETITOR):
    print(f"{r[0]}  {r[3]:10s} {r[1]:45s} {r[2]} | {c}")
ok = all(r[3] == "OK" for r in results)
print("Race checks PASSED: every rule held when two users acted at the same moment." if ok else "Race checks FAILED")
sys.exit(0 if ok else 1)
