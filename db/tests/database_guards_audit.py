"""Database guard audit (TeamSQL, Milestone 4).

Every limitation of the proposal that a single SQL statement could break is attacked directly in SQL,
without the application. Each attack runs in its own transaction that is rolled back (also the checks
that PostgreSQL runs at COMMIT are forced with SET CONSTRAINTS ALL IMMEDIATE), so nothing changes.
Expected: BLOCKED for every rule, except two that only the application can check:
  U3  password_hash must be a bcrypt hash: the database cannot tell how a string was produced; the only
      code that writes password_hash is routes/auth.py (_hash_password, NFR-01).
  D1  a new deliverable only for an active collaboration: the seed loads history (deliverables of
      collaborations that were cancelled later), so the rule cannot be a table rule; the INSERT in
      deliverables_repository.py requires an active collaboration, and FR-10 is still guarded both ways.
Run on the seeded database (schema.sql + seed.py):
    python db/tests/database_guards_audit.py          (uses DATABASE_URL, like app.py)
"""
import os
import sys

import psycopg

DB = os.environ.get("DATABASE_URL")
if not DB:
    sys.exit("Set DATABASE_URL first (the seeded database).")
APP_ONLY = {"U3", "D1"}
FREE = ("(SELECT cr.creator_id FROM creators cr JOIN users u ON u.user_id = cr.creator_id AND u.status = 'active' "
        "WHERE NOT EXISTS (SELECT 1 FROM applications a WHERE a.campaign_id = {c} AND a.creator_id = cr.creator_id) "
        "AND NOT EXISTS (SELECT 1 FROM invitations i WHERE i.campaign_id = {c} AND i.creator_id = cr.creator_id) "
        "AND NOT EXISTS (SELECT 1 FROM collaborations co WHERE co.campaign_id = {c} AND co.creator_id = cr.creator_id) "
        "ORDER BY 1 LIMIT 1)")

ATTACKS = [
    # owner, id, proposal rule, attack
    ("users", "U1", "E-mail unique, case-insensitive (FR-01)",
     "INSERT INTO users (email, password_hash, role) VALUES ('Brand1@Example.com', '$2b$12$x', 'brand')"),
    ("users", "U2", "Only admin, brand, creator roles (FR-01)",
     "INSERT INTO users (email, password_hash, role) VALUES ('x1@example.com', '$2b$12$x', 'superuser')"),
    ("users", "U3", "Passwords only as bcrypt hashes (NFR-01)",
     "INSERT INTO users (email, password_hash, role) VALUES ('x2@example.com', 'Test1234!', 'creator')"),
    ("users", "U4", "Brand profile only for a brand account (FR-02)",
     "INSERT INTO brands (brand_id, company_name, industry) VALUES (106, 'Fake', 'Technology')"),
    ("users", "U5", "A user with a profile cannot change role",
     "UPDATE users SET role = 'creator' WHERE user_id = 6"),
    ("users", "U6", "Delete a user only without business records (FR-16)",
     "DELETE FROM users WHERE user_id = 6"),
    ("niches", "N1", "Niche names unique",
     "INSERT INTO niches (name) VALUES ((SELECT name FROM niches ORDER BY niche_id LIMIT 1))"),
    ("niches", "N2", "Delete a niche only if unused",
     "DELETE FROM niches WHERE niche_id = (SELECT niche_id FROM campaigns LIMIT 1)"),
    ("creators", "C1", "Followers not negative (FR-03)",
     "UPDATE creators SET follower_count = -1 WHERE creator_id = 106"),
    ("creators", "C2", "Creator profile only for a creator account (FR-03)",
     "INSERT INTO creators (creator_id, display_name, main_platform) VALUES (6, 'Fake', 'x')"),
    ("campaigns", "K1", "Budget positive, end date not before start (FR-04)",
     "UPDATE campaigns SET end_date = start_date - 1 WHERE campaign_id = 1"),
    ("campaigns", "K2", "Delete a campaign only without requests or collaborations (FR-04)",
     "DELETE FROM campaigns WHERE campaign_id = 1"),
    ("campaigns", "K3", "Budget never below the committed fees (budget rule)",
     "UPDATE campaigns SET budget = 1 WHERE campaign_id = (SELECT campaign_id FROM collaborations "
     "WHERE status <> 'cancelled' LIMIT 1)"),
    ("campaigns", "K4", "Closing a campaign cancels its pending requests (FR-04)",
     "UPDATE campaigns SET status = 'closed' WHERE campaign_id = (SELECT campaign_id FROM applications "
     "WHERE status = 'pending' LIMIT 1)"),
    ("applications", "A1", "One application per campaign and creator (FR-06)",
     "INSERT INTO applications (campaign_id, creator_id, proposed_fee) VALUES (1, 135, 100)"),
    ("applications", "A2", "Apply only to an open campaign (FR-06)",
     f"INSERT INTO applications (campaign_id, creator_id, proposed_fee) VALUES (3, {FREE.format(c=3)}, 100)"),
    ("applications", "A3", "No application when the pair already has a collaboration (FR-06)",
     "INSERT INTO applications (campaign_id, creator_id, proposed_fee) SELECT co.campaign_id, co.creator_id, 100 "
     "FROM collaborations co WHERE co.invitation_id IS NOT NULL AND co.status = 'active' AND NOT EXISTS "
     "(SELECT 1 FROM applications a WHERE a.campaign_id = co.campaign_id AND a.creator_id = co.creator_id) LIMIT 1"),
    ("applications", "A4", "Fee positive (FR-06)",
     "UPDATE applications SET proposed_fee = 0 WHERE application_id = 1"),
    ("applications", "A5", "Fee not above the campaign budget (FR-06)",
     "UPDATE applications SET proposed_fee = 99999999 WHERE application_id = 1"),
    ("applications", "A6", "Edit only while pending (FR-06)",
     "UPDATE applications SET proposed_fee = 1 WHERE application_id = 5"),
    ("applications", "A7", "Accepted / rejected / withdrawn is final (FR-06, FR-07)",
     "UPDATE applications SET status = 'pending', resolved_at = NULL WHERE application_id = 9"),
    ("applications", "A8", "Delete only a pending application (FR-06)",
     "DELETE FROM applications WHERE application_id = 9"),
    ("invitations", "I1", "Invite only to an open campaign (FR-08)",
     f"INSERT INTO invitations (campaign_id, creator_id, offered_fee) VALUES (3, {FREE.format(c=3)}, 100)"),
    ("invitations", "I2", "Declined / accepted invitation is final (FR-09)",
     "UPDATE invitations SET status = 'pending', resolved_at = NULL WHERE invitation_id = "
     "(SELECT invitation_id FROM invitations WHERE status = 'declined' LIMIT 1)"),
    ("collaborations", "L1", "At most one collaboration per pair (FR-07, FR-09)",
     "INSERT INTO collaborations (campaign_id, creator_id, invitation_id, agreed_fee) SELECT co.campaign_id, "
     "co.creator_id, i.invitation_id, 100 FROM collaborations co JOIN invitations i USING (campaign_id, creator_id) "
     "WHERE co.application_id IS NOT NULL LIMIT 1"),
    ("collaborations", "L2", "A collaboration only from an ACCEPTED request (FR-07, FR-09)",
     "INSERT INTO collaborations (campaign_id, creator_id, application_id, agreed_fee) VALUES (2, 164, 9, 3200)"),
    ("collaborations", "L3", "Agreed fee = the fee of the accepted request (FR-07)",
     "UPDATE collaborations SET agreed_fee = agreed_fee * 10 WHERE collaboration_id = 5"),
    ("collaborations", "L4", "Committed fees of a campaign never above its budget (budget rule)",
     "UPDATE applications SET status = 'accepted', resolved_at = now() WHERE application_id = (SELECT a.application_id "
     "FROM applications a JOIN campaigns c USING (campaign_id) WHERE a.status = 'pending' AND a.proposed_fee > c.budget - "
     "(SELECT COALESCE(SUM(agreed_fee), 0) FROM collaborations co WHERE co.campaign_id = c.campaign_id AND co.status <> "
     "'cancelled') AND NOT EXISTS (SELECT 1 FROM collaborations co WHERE co.campaign_id = a.campaign_id AND co.creator_id "
     "= a.creator_id) ORDER BY 1 LIMIT 1); INSERT INTO collaborations (campaign_id, creator_id, application_id, agreed_fee) "
     "SELECT campaign_id, creator_id, application_id, proposed_fee FROM applications WHERE status = 'accepted' AND NOT "
     "EXISTS (SELECT 1 FROM collaborations co WHERE co.application_id = applications.application_id) LIMIT 1"),
    ("collaborations", "L5", "Complete only when all deliverables are approved (FR-10)",
     "UPDATE collaborations SET status = 'completed', ended_at = now() WHERE collaboration_id = 5"),
    ("collaborations", "L6", "Cancel only while no deliverable is approved (FR-10)",
     "UPDATE collaborations SET status = 'cancelled', ended_at = now() WHERE collaboration_id = "
     "(SELECT collaboration_id FROM deliverables WHERE status = 'approved' AND collaboration_id IN "
     "(SELECT collaboration_id FROM collaborations WHERE status = 'active') LIMIT 1)"),
    ("collaborations", "L7", "Completed / cancelled is final (FR-10)",
     "UPDATE collaborations SET status = 'active', ended_at = NULL WHERE collaboration_id = 4"),
    ("payments", "P1", "Paid + pending never above the agreed fee (FR-13, NFR-08)",
     "INSERT INTO payments (collaboration_id, amount) VALUES (5, 999999)"),
    ("payments", "P2", "Amount of a pending payment cannot be enlarged (FR-13)",
     "UPDATE payments SET amount = amount * 100 WHERE payment_id = (SELECT payment_id FROM payments "
     "WHERE status = 'pending' LIMIT 1)"),
    ("payments", "P3", "A paid payment cannot be deleted (roles: admin)",
     "DELETE FROM payments WHERE payment_id = (SELECT payment_id FROM payments WHERE status = 'paid' LIMIT 1)"),
    ("payments", "P4", "Paid / failed is final (FR-13)",
     "UPDATE payments SET status = 'pending', paid_at = NULL WHERE payment_id = (SELECT payment_id FROM payments "
     "WHERE status = 'paid' LIMIT 1)"),
    ("payments", "P5", "No new payment on a cancelled collaboration (FR-10, FR-13)",
     "INSERT INTO payments (collaboration_id, amount) VALUES (4, 1)"),
    ("deliverables", "D1", "Deliverables only for an active collaboration (FR-11)",
     "INSERT INTO deliverables (collaboration_id, title, due_date) VALUES (4, 'x', CURRENT_DATE + 7)"),
    ("deliverables", "D2", "Delete a deliverable only before submission (FR-11)",
     "DELETE FROM deliverables WHERE deliverable_id = 1"),
    ("deliverables", "D3", "Approved is final (FR-12)",
     "UPDATE deliverables SET status = 'submitted', approved_at = NULL WHERE deliverable_id = 7"),
    ("deliverables", "D4", "Pending deliverable has no content link (FR-11)",
     "UPDATE deliverables SET content_url = 'https://x.example' WHERE deliverable_id = 8"),
    ("revision_requests", "V1", "Revision only for a submitted deliverable (FR-12)",
     "INSERT INTO revision_requests (deliverable_id, feedback) VALUES (7, 'again')"),
    ("performance_metrics", "M1", "Metrics only for approved deliverables (FR-14)",
     "INSERT INTO performance_metrics (deliverable_id, measured_on, views) VALUES (8, CURRENT_DATE, 1)"),
    ("performance_metrics", "M2", "One snapshot per deliverable and day (FR-14)",
     "INSERT INTO performance_metrics (deliverable_id, measured_on) SELECT deliverable_id, measured_on "
     "FROM performance_metrics LIMIT 1"),
    ("performance_metrics", "M3", "Cumulative values never go down (FR-14)",
     "UPDATE performance_metrics SET views = 0 WHERE performance_metric_id = (SELECT p.performance_metric_id FROM "
     "performance_metrics p JOIN deliverables d USING (deliverable_id) JOIN collaborations co USING (collaboration_id) "
     "WHERE co.status = 'active' AND EXISTS (SELECT 1 FROM performance_metrics q WHERE q.deliverable_id = "
     "p.deliverable_id AND q.measured_on < p.measured_on AND q.views > 0) LIMIT 1)"),
    ("performance_metrics", "M4", "Counts not negative (FR-14)",
     "UPDATE performance_metrics SET likes = -5 WHERE performance_metric_id = 1"),
]

results = []
with psycopg.connect(DB) as conn:
    for owner, rid, rule, sql in ATTACKS:
        try:
            with conn.transaction():
                cur = conn.execute(sql)
                n = cur.rowcount
                conn.execute("SET CONSTRAINTS ALL IMMEDIATE")     # run the checks that wait for COMMIT
                raise RuntimeError(f"ALLOWED:{n}")
        except RuntimeError as r:
            n = int(str(r).split(":")[1])
            results.append((rid, owner, rule, "ALLOWED" if n > 0 else "NO ROW", f"{n} row(s) changed, rolled back"))
        except psycopg.Error as e:
            msg = (e.diag.message_primary or str(e)).split("\n")[0]
            results.append((rid, owner, rule, "BLOCKED", f"{e.sqlstate} {msg[:80]}"))

ok = True
for rid, owner, rule, outcome, detail in results:
    expected = "ALLOWED" if rid in APP_ONLY else "BLOCKED"
    ok &= outcome == expected
    note = "  (application rule, see top of file)" if rid in APP_ONLY else ""
    print(f"{rid:3s} {outcome:8s} {owner:20s} {rule[:60]:60s} {detail}{note}")
blocked = sum(r[3] == "BLOCKED" for r in results)
print(f"\n{blocked} of {len(results)} rules refused by PostgreSQL itself; "
      f"{len(APP_ONLY)} are application rules by design.")
print("Database guard audit PASSED" if ok else "Database guard audit FAILED")
sys.exit(0 if ok else 1)
