-- Raw SQL CRUD operations for the tables collaborations and payments (owner: Emir Selim İslam).
-- These are the same statements the Flask routes run (routes/collaborations.py). There, every
-- value is a %(name)s parameter; here the ids come from the small temporary table "demo".
--
-- Prerequisite: schema.sql and seed.py have been run.
-- The whole file runs inside ONE transaction that ends with ROLLBACK, so the database is left
-- exactly as it was. (A 'paid' payment can never be deleted, so this is the only clean way to demo.)
--
-- How to run:
--   psql:    psql -d teamsql -f db/crud/collaborations_payments_crud.sql      (prints every result)
--   pgAdmin: select and run (F5) one step at a time, from BEGIN at the top to ROLLBACK at the end.
--            If a step shows an error, run ROLLBACK; and start again from BEGIN.

BEGIN;

-- 0. Pick a demo case from the seed data: a creator who has BOTH a pending application and a
--    pending invitation for the same open campaign (no collaboration yet) and whose fee still fits
--    into the campaign budget (the budget guard of schema.sql refuses anything else).
CREATE TEMP TABLE demo AS
SELECT a.application_id, i.invitation_id, a.campaign_id, a.creator_id, a.proposed_fee,
       c.brand_id, NULL::int AS collaboration_id
FROM applications a
JOIN invitations i USING (campaign_id, creator_id)
JOIN campaigns c   USING (campaign_id)
WHERE a.status = 'pending' AND i.status = 'pending' AND c.status = 'open'
  AND NOT EXISTS (SELECT 1 FROM collaborations x
                  WHERE x.campaign_id = a.campaign_id AND x.creator_id = a.creator_id)
  AND a.proposed_fee <= c.budget - (SELECT COALESCE(SUM(x.agreed_fee), 0) FROM collaborations x
                                    WHERE x.campaign_id = c.campaign_id AND x.status <> 'cancelled')
ORDER BY a.application_id
LIMIT 1;
SELECT * FROM demo;

-- ═══════════════════ CREATE a collaboration (FR-07, NFR-05) ═══════════════════
-- When the brand accepts the application, three statements run in ONE transaction
-- (in Flask: "with transaction():"). Steps 1 and 3 change Erdem's tables (applications,
-- invitations); step 2 is the INSERT into my table. If any step fails, all three are undone.

-- 1. Guarded update: only a still-pending application can be accepted
UPDATE applications
SET status = 'accepted', resolved_at = now()
WHERE application_id = (SELECT application_id FROM demo) AND status = 'pending'
RETURNING application_id, status, resolved_at;

-- 2. CREATE · the collaboration, with agreed_fee copied from the accepted offer.
--    The composite FK (application_id, campaign_id, creator_id) guarantees that the source
--    application belongs to the same campaign and creator.
INSERT INTO collaborations (campaign_id, creator_id, application_id, agreed_fee)
SELECT campaign_id, creator_id, application_id, proposed_fee
FROM applications
WHERE application_id = (SELECT application_id FROM demo) AND status = 'accepted'
RETURNING collaboration_id, campaign_id, creator_id, application_id, invitation_id, agreed_fee, status;

UPDATE demo SET collaboration_id = (SELECT collaboration_id FROM collaborations
                                    WHERE application_id = demo.application_id);

-- 3. The competing pending invitation of the same pair is cancelled automatically
UPDATE invitations
SET status = 'cancelled', resolved_at = now()
WHERE campaign_id = (SELECT campaign_id FROM demo) AND creator_id = (SELECT creator_id FROM demo)
  AND status = 'pending'
RETURNING invitation_id, status;

-- ═══════════════════ READ collaborations (FR-10) ═══════════════════
-- 4. READ · the brand's collaborations with paid / pending amounts · GET /collaborations
--    Payments are summed per collaboration first (derived table), so each collaboration is one row.
SELECT co.collaboration_id, ca.title AS campaign, cr.display_name AS creator, co.agreed_fee, co.status,
       COALESCE(p.paid, 0) AS paid, COALESCE(p.pending, 0) AS pending, co.created_at::date AS since
FROM collaborations co
JOIN campaigns ca ON ca.campaign_id = co.campaign_id
JOIN creators cr  ON cr.creator_id = co.creator_id
LEFT JOIN (SELECT collaboration_id,
                  SUM(amount) FILTER (WHERE status = 'paid')    AS paid,
                  SUM(amount) FILTER (WHERE status = 'pending') AS pending
           FROM payments GROUP BY collaboration_id) p ON p.collaboration_id = co.collaboration_id
WHERE ca.brand_id = (SELECT brand_id FROM demo)
ORDER BY co.created_at DESC
LIMIT 5;

-- ═══════════════════ CREATE payments (FR-13, NFR-08) ═══════════════════
-- Rule: paid + pending + new amount <= agreed_fee. It spans several rows, so no CHECK can
-- express it. The collaboration row is locked first (FOR UPDATE): a second payment request
-- for the same collaboration has to wait, so two requests can never both pass the check.

-- 5a. Lock the collaboration row (in Flask: the first statement inside "with transaction():")
SELECT collaboration_id, agreed_fee, status
FROM collaborations
WHERE collaboration_id = (SELECT collaboration_id FROM demo)
FOR UPDATE;

-- 5b. CREATE · record a payment of 40 % of the fee · POST /collaborations/<id>/payments
--     The INSERT only happens if the collaboration is not cancelled and the cap allows it.
INSERT INTO payments (collaboration_id, amount, note)
SELECT co.collaboration_id, round(co.agreed_fee * 0.40, 2), 'First instalment (40 %)'
FROM collaborations co
WHERE co.collaboration_id = (SELECT collaboration_id FROM demo)
  AND co.status <> 'cancelled'
  AND (SELECT COALESCE(SUM(amount), 0) FROM payments
       WHERE collaboration_id = co.collaboration_id AND status IN ('paid', 'pending'))
      + round(co.agreed_fee * 0.40, 2) <= co.agreed_fee
RETURNING payment_id, amount, status, recorded_at;

-- 6. UPDATE · mark it paid (guarded: only a pending payment can become paid) · POST /payments/<id>/paid
UPDATE payments
SET status = 'paid', paid_at = now()
WHERE collaboration_id = (SELECT collaboration_id FROM demo) AND status = 'pending'
RETURNING payment_id, amount, status, paid_at;

-- 7. CREATE · second payment, 30 % of the fee, stays pending (same statement as 5b)
INSERT INTO payments (collaboration_id, amount, note)
SELECT co.collaboration_id, round(co.agreed_fee * 0.30, 2), 'Second instalment (30 %)'
FROM collaborations co
WHERE co.collaboration_id = (SELECT collaboration_id FROM demo)
  AND co.status <> 'cancelled'
  AND (SELECT COALESCE(SUM(amount), 0) FROM payments
       WHERE collaboration_id = co.collaboration_id AND status IN ('paid', 'pending'))
      + round(co.agreed_fee * 0.30, 2) <= co.agreed_fee
RETURNING payment_id, amount, status;

-- 8. CREATE (refused) · another 50 %: 40 + 30 + 50 > 100 %, so the cap blocks it -> 0 rows, "INSERT 0 0"
INSERT INTO payments (collaboration_id, amount, note)
SELECT co.collaboration_id, round(co.agreed_fee * 0.50, 2), 'Too much'
FROM collaborations co
WHERE co.collaboration_id = (SELECT collaboration_id FROM demo)
  AND co.status <> 'cancelled'
  AND (SELECT COALESCE(SUM(amount), 0) FROM payments
       WHERE collaboration_id = co.collaboration_id AND status IN ('paid', 'pending'))
      + round(co.agreed_fee * 0.50, 2) <= co.agreed_fee
RETURNING payment_id, amount;

-- 9. READ · payment history and totals of the collaboration · GET /collaborations/<id>
SELECT payment_id, amount, status, note, recorded_at, paid_at
FROM payments
WHERE collaboration_id = (SELECT collaboration_id FROM demo)
ORDER BY recorded_at, payment_id;

SELECT co.agreed_fee,
       COALESCE(SUM(p.amount) FILTER (WHERE p.status = 'paid'), 0)    AS paid,
       COALESCE(SUM(p.amount) FILTER (WHERE p.status = 'pending'), 0) AS pending,
       co.agreed_fee - COALESCE(SUM(p.amount) FILTER (WHERE p.status IN ('paid', 'pending')), 0)
                                                                      AS still_available
FROM collaborations co
LEFT JOIN payments p ON p.collaboration_id = co.collaboration_id
WHERE co.collaboration_id = (SELECT collaboration_id FROM demo)
GROUP BY co.collaboration_id;

-- 9b. READ · the creator's own payment history over all its collaborations (FR-13) · GET /payments
--     Window functions give the totals over all rows while LIMIT returns one page of 20.
SELECT p.payment_id, ca.title AS campaign, b.company_name AS brand, p.amount, p.status,
       p.recorded_at::date AS recorded, p.paid_at::date AS paid,
       SUM(p.amount) FILTER (WHERE p.status = 'paid')    OVER () AS total_paid,
       SUM(p.amount) FILTER (WHERE p.status = 'pending') OVER () AS total_pending
FROM payments p
JOIN collaborations co ON co.collaboration_id = p.collaboration_id
JOIN campaigns ca      ON ca.campaign_id = co.campaign_id
JOIN brands b          ON b.brand_id = ca.brand_id
WHERE co.creator_id = (SELECT creator_id FROM demo)
ORDER BY p.recorded_at DESC, p.payment_id DESC
LIMIT 20;

-- ═══════════════════ UPDATE collaborations (FR-10) ═══════════════════
-- 10. UPDATE (refused) · complete: only if there is at least one deliverable and all are approved.
--     This collaboration has no deliverables yet -> 0 rows, "UPDATE 0".
UPDATE collaborations co
SET status = 'completed', ended_at = now()
WHERE co.collaboration_id = (SELECT collaboration_id FROM demo)
  AND co.status = 'active'
  AND EXISTS     (SELECT 1 FROM deliverables d WHERE d.collaboration_id = co.collaboration_id)
  AND NOT EXISTS (SELECT 1 FROM deliverables d WHERE d.collaboration_id = co.collaboration_id
                                                 AND d.status <> 'approved')
RETURNING collaboration_id, status;

-- 11. UPDATE · cancel: allowed while no deliverable is approved. In the same transaction the
--     pending payments become 'failed' (a cancelled deal must not keep money pending).
UPDATE collaborations co
SET status = 'cancelled', ended_at = now()
WHERE co.collaboration_id = (SELECT collaboration_id FROM demo)
  AND co.status = 'active'
  AND NOT EXISTS (SELECT 1 FROM deliverables d WHERE d.collaboration_id = co.collaboration_id
                                                 AND d.status = 'approved')
RETURNING collaboration_id, status, ended_at;

UPDATE payments
SET status = 'failed'
WHERE collaboration_id = (SELECT collaboration_id FROM demo) AND status = 'pending'
RETURNING payment_id, amount, status;

-- ═══════════════════ DELETE a payment (admin) ═══════════════════
-- 12. DELETE · a failed payment can be deleted · POST /payments/<id>/delete
--     (a paid one cannot: the trigger trg_protect_final_payments rejects it, see the tests file)
DELETE FROM payments
WHERE collaboration_id = (SELECT collaboration_id FROM demo) AND status = 'failed'
RETURNING payment_id, amount, status;

-- 13. READ · final state: cancelled collaboration, the paid payment is kept for the records
SELECT co.collaboration_id, co.status, co.agreed_fee, p.payment_id, p.amount, p.status AS payment_status
FROM collaborations co
LEFT JOIN payments p ON p.collaboration_id = co.collaboration_id
WHERE co.collaboration_id = (SELECT collaboration_id FROM demo);

-- ═══════════════════ DELETE a collaboration (admin) ═══════════════════
-- 14. DELETE · POST /collaborations/<id>/delete · only a collaboration without deliverables and
--     payments (Milestone 2 delete rule); its source request is kept.
--     The demo collaboration has payments, so the guarded DELETE removes nothing ("DELETE 0"):
DELETE FROM collaborations co
WHERE co.collaboration_id = (SELECT collaboration_id FROM demo)
  AND NOT EXISTS (SELECT 1 FROM deliverables d WHERE d.collaboration_id = co.collaboration_id)
  AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.collaboration_id = co.collaboration_id)
RETURNING co.collaboration_id;

--     A collaboration that was created and never used can be deleted ("DELETE 1"):
--     accept another pending application, create its collaboration, then delete it.
WITH accepted AS (
    UPDATE applications SET status = 'accepted', resolved_at = now()
    WHERE application_id = (SELECT a.application_id
                            FROM applications a
                            JOIN campaigns c ON c.campaign_id = a.campaign_id
                            WHERE a.status = 'pending' AND c.status = 'open'
                              AND NOT EXISTS (SELECT 1 FROM collaborations x
                                              WHERE x.campaign_id = a.campaign_id AND x.creator_id = a.creator_id)
                            ORDER BY a.application_id
                            LIMIT 1)
    RETURNING application_id, campaign_id, creator_id, proposed_fee
)
INSERT INTO collaborations (campaign_id, creator_id, application_id, agreed_fee)
SELECT campaign_id, creator_id, application_id, proposed_fee FROM accepted
RETURNING collaboration_id, application_id;

DELETE FROM collaborations co
WHERE co.collaboration_id = (SELECT max(collaboration_id) FROM collaborations)
  AND NOT EXISTS (SELECT 1 FROM deliverables d WHERE d.collaboration_id = co.collaboration_id)
  AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.collaboration_id = co.collaboration_id)
RETURNING co.collaboration_id, co.application_id;

-- Undo everything above: the seed data is unchanged
ROLLBACK;
