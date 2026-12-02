-- Data consistency checks for collaborations and payments (owner: Emir Selim İslam).
-- Rules that span rows or tables cannot be CHECK constraints; the app enforces them in transactions.
-- This file proves that the seed data obeys them: every line must show 0 violations.
-- Prerequisite: schema.sql and seed.py. Read-only: it changes nothing.

SELECT 'collaborations: fee differs from the accepted offer' AS rule_checked, count(*) AS violations
FROM collaborations c LEFT JOIN applications a ON a.application_id = c.application_id
LEFT JOIN invitations i ON i.invitation_id = c.invitation_id
WHERE c.agreed_fee <> COALESCE(a.proposed_fee, i.offered_fee) OR COALESCE(a.status, i.status) <> 'accepted'
UNION ALL
SELECT 'payments: paid + pending above the agreed fee', count(*)
FROM collaborations c JOIN (SELECT collaboration_id, SUM(amount) AS s FROM payments
                            WHERE status IN ('paid','pending') GROUP BY collaboration_id) p USING (collaboration_id)
WHERE p.s > c.agreed_fee
UNION ALL
SELECT 'payments: pending payment on a cancelled collaboration', count(*)
FROM payments p JOIN collaborations c USING (collaboration_id) WHERE c.status = 'cancelled' AND p.status = 'pending'
UNION ALL
SELECT 'collaborations: completed without all deliverables approved', count(*)
FROM collaborations c WHERE c.status = 'completed'
  AND (NOT EXISTS (SELECT 1 FROM deliverables d WHERE d.collaboration_id = c.collaboration_id)
       OR EXISTS (SELECT 1 FROM deliverables d WHERE d.collaboration_id = c.collaboration_id AND d.status <> 'approved'));
