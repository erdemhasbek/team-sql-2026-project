-- Raw SQL CRUD operations for the tables applications and invitations (owner: Erdem Hasbek).
-- Requirements: FR-06 (apply), FR-07 (brand accepts/rejects), FR-08 (invite), FR-09 (creator
-- answers an invitation), NFR-05 (acceptance is one transaction).
-- In Flask every value is a %(name)s parameter; here the ids come from the small temporary table "demo".
--
-- Prerequisite: schema.sql and seed.py have been run.
-- The whole file runs inside ONE transaction that ends with ROLLBACK, so the database is left
-- exactly as it was.
--
-- How to run:
--   psql:    psql -d teamsql -f db/crud/applications_invitations_crud.sql      (prints every result)
--   pgAdmin: select and run (F5) one step at a time, from BEGIN at the top to ROLLBACK at the end.
--            If a step shows an error, run ROLLBACK; and start again from BEGIN.
--
-- Every status change is a GUARDED UPDATE: the WHERE clause contains the expected current status
-- (status = 'pending') and the owner (creator_id / brand_id). If it changes 0 rows, the transition
-- was not allowed, and the app rolls back and shows an error.

BEGIN;

-- 0. Pick demo cases from the seed data.
--    Pair A: an open campaign and an active creator with NO application, invitation or
--            collaboration yet (used for the full apply -> invite -> accept flow).
--    Pair B: a second such creator for the same campaign (apply, then delete).
--    pending_app / pending_inv: existing pending requests of the seed data (reject, withdraw, decline).
CREATE TEMP TABLE demo AS
WITH free_pairs AS (
    SELECT ca.campaign_id, ca.brand_id, cr.creator_id,
           ROW_NUMBER() OVER (PARTITION BY ca.campaign_id ORDER BY cr.creator_id) AS rn
    FROM campaigns ca
    JOIN creators cr ON TRUE
    JOIN users u     ON u.user_id = cr.creator_id AND u.status = 'active'
    WHERE ca.status = 'open'
      AND NOT EXISTS (SELECT 1 FROM applications a
                      WHERE a.campaign_id = ca.campaign_id AND a.creator_id = cr.creator_id)
      AND NOT EXISTS (SELECT 1 FROM invitations i
                      WHERE i.campaign_id = ca.campaign_id AND i.creator_id = cr.creator_id)
      AND NOT EXISTS (SELECT 1 FROM collaborations co
                      WHERE co.campaign_id = ca.campaign_id AND co.creator_id = cr.creator_id)
)
SELECT a.campaign_id, a.brand_id,
       a.creator_id AS creator_a, b.creator_id AS creator_b,
       NULL::int AS application_a, NULL::int AS application_b, NULL::int AS invitation_a,
       (SELECT application_id FROM applications WHERE status = 'pending'
        ORDER BY application_id LIMIT 1)                     AS pending_app,
       (SELECT ca.brand_id FROM applications a JOIN campaigns ca USING (campaign_id)
        WHERE a.status = 'pending' ORDER BY a.application_id LIMIT 1) AS pending_app_brand,
       (SELECT application_id FROM applications WHERE status = 'pending'
        ORDER BY application_id OFFSET 1 LIMIT 1)            AS pending_app2,
       (SELECT invitation_id FROM invitations WHERE status = 'pending'
        ORDER BY invitation_id LIMIT 1)                      AS pending_inv
FROM free_pairs a
JOIN free_pairs b ON b.campaign_id = a.campaign_id AND b.rn = 2
WHERE a.rn = 1
ORDER BY a.campaign_id
LIMIT 1;
SELECT * FROM demo;


-- ═══════════════════ CREATE an application (FR-06) ═══════════════════
-- 1. CREATE · creator A applies · POST /campaigns/<id>/apply
--    Only to an OPEN campaign, and only if the pair has no collaboration (rule 3).
--    "One application per pair" is enforced by UNIQUE (campaign_id, creator_id).
--    0 rows inserted -> campaign is closed or a collaboration exists -> show an error.
INSERT INTO applications (campaign_id, creator_id, proposed_fee, cover_note)
SELECT ca.campaign_id, d.creator_a, 1500.00, 'I make weekly videos for this audience.'
FROM demo d
JOIN campaigns ca ON ca.campaign_id = d.campaign_id
WHERE ca.status = 'open'
  AND NOT EXISTS (SELECT 1 FROM collaborations co
                  WHERE co.campaign_id = d.campaign_id AND co.creator_id = d.creator_a)
RETURNING application_id, campaign_id, creator_id, proposed_fee, status, created_at;

UPDATE demo SET application_a = (SELECT application_id FROM applications
                                 WHERE campaign_id = demo.campaign_id AND creator_id = demo.creator_a);

-- 2. A second application for the same pair is rejected by the database (UNIQUE).
--    (Shown with a savepoint so the demo transaction can go on.)
SAVEPOINT dup;
INSERT INTO applications (campaign_id, creator_id, proposed_fee)
SELECT campaign_id, creator_a, 900.00 FROM demo;        -- ERROR: duplicate key ... applications_campaign_id_creator_id_key
ROLLBACK TO SAVEPOINT dup;

-- 3. CREATE · creator B also applies (deleted again in step 12)
INSERT INTO applications (campaign_id, creator_id, proposed_fee, cover_note)
SELECT ca.campaign_id, d.creator_b, 800.00, NULL
FROM demo d JOIN campaigns ca ON ca.campaign_id = d.campaign_id
WHERE ca.status = 'open'
  AND NOT EXISTS (SELECT 1 FROM collaborations co
                  WHERE co.campaign_id = d.campaign_id AND co.creator_id = d.creator_b)
RETURNING application_id, creator_id, proposed_fee, status;

UPDATE demo SET application_b = (SELECT application_id FROM applications
                                 WHERE campaign_id = demo.campaign_id AND creator_id = demo.creator_b);


-- ═══════════════════ READ applications (FR-06, FR-07) ═══════════════════
-- 4. READ · the creator's own applications · GET /my/applications   (20 rows per page, NFR-06)
SELECT a.application_id, ca.title AS campaign, b.company_name AS brand,
       a.proposed_fee, a.status, a.created_at::date AS applied_on, a.resolved_at::date AS resolved_on
FROM applications a
JOIN campaigns ca ON ca.campaign_id = a.campaign_id
JOIN brands b     ON b.brand_id = ca.brand_id
WHERE a.creator_id = (SELECT creator_a FROM demo)
ORDER BY a.created_at DESC
LIMIT 20 OFFSET 0;

-- 5. READ · applications to one campaign, for the brand that owns it · GET /brands/campaigns/<id>/applications
--    The brand_id condition is the ownership check: another brand gets 0 rows (-> 403 in Flask).
SELECT a.application_id, cr.display_name AS creator, cr.main_platform, cr.follower_count,
       a.proposed_fee, a.cover_note, a.status, a.created_at::date AS applied_on
FROM applications a
JOIN campaigns ca ON ca.campaign_id = a.campaign_id
JOIN creators cr  ON cr.creator_id = a.creator_id
WHERE a.campaign_id = (SELECT campaign_id FROM demo)
  AND ca.brand_id   = (SELECT brand_id FROM demo)
ORDER BY (a.status = 'pending') DESC, a.created_at
LIMIT 20 OFFSET 0;


-- ═══════════════════ UPDATE applications (FR-06, FR-07) ═══════════════════
-- 6. UPDATE · creator A edits the application while it is pending · POST /applications/<id>/edit
UPDATE applications
SET proposed_fee = 1350.00, cover_note = 'Updated offer: 2 videos + 3 stories.'
WHERE application_id = (SELECT application_a FROM demo)
  AND creator_id     = (SELECT creator_a FROM demo)      -- only the owner
  AND status = 'pending'                                 -- only while pending
RETURNING application_id, proposed_fee, cover_note, status;

-- 7. UPDATE · creator withdraws a pending application (guarded update)
UPDATE applications
SET status = 'withdrawn', resolved_at = now()
WHERE application_id = (SELECT pending_app2 FROM demo) AND status = 'pending'
RETURNING application_id, status, resolved_at;

-- 8. UPDATE · the brand rejects a pending application (FR-07, guarded update + ownership)
UPDATE applications a
SET status = 'rejected', resolved_at = now()
FROM campaigns ca
WHERE a.application_id = (SELECT pending_app FROM demo)
  AND ca.campaign_id = a.campaign_id
  AND ca.brand_id = (SELECT pending_app_brand FROM demo)     -- logged-in brand owns the campaign
  AND a.status = 'pending'
RETURNING a.application_id, a.status, a.resolved_at;

-- 9. The same rejection again changes 0 rows: 'rejected' is final (invalid transition).
UPDATE applications SET status = 'rejected', resolved_at = now()
WHERE application_id = (SELECT pending_app FROM demo) AND status = 'pending'
RETURNING application_id;                                -- (0 rows)


-- ═══════════════════ CREATE an invitation (FR-08) ═══════════════════
-- 10. CREATE · the brand invites creator A to its own open campaign · POST /brands/campaigns/<id>/invite/<creator_id>
--     Allowed although A already applied: only an existing collaboration blocks an invitation.
INSERT INTO invitations (campaign_id, creator_id, offered_fee, message)
SELECT ca.campaign_id, d.creator_a, 1200.00, 'We would love to work with you on this campaign.'
FROM demo d
JOIN campaigns ca ON ca.campaign_id = d.campaign_id
WHERE ca.status = 'open'
  AND ca.brand_id = d.brand_id                           -- only the owner brand can invite
  AND NOT EXISTS (SELECT 1 FROM collaborations co
                  WHERE co.campaign_id = d.campaign_id AND co.creator_id = d.creator_a)
RETURNING invitation_id, campaign_id, creator_id, offered_fee, status;

UPDATE demo SET invitation_a = (SELECT invitation_id FROM invitations
                                WHERE campaign_id = demo.campaign_id AND creator_id = demo.creator_a);


-- ═══════════════════ READ invitations (FR-08, FR-09) ═══════════════════
-- 11. READ · the creator's invitations, pending first · GET /my/invitations
SELECT i.invitation_id, ca.title AS campaign, b.company_name AS brand, i.offered_fee,
       i.message, i.status, i.created_at::date AS invited_on
FROM invitations i
JOIN campaigns ca ON ca.campaign_id = i.campaign_id
JOIN brands b     ON b.brand_id = ca.brand_id
WHERE i.creator_id = (SELECT creator_a FROM demo)
ORDER BY (i.status = 'pending') DESC, i.created_at DESC
LIMIT 20 OFFSET 0;


-- ═══════════════════ DELETE (FR-06, FR-08) ═══════════════════
-- 12. DELETE · creator B deletes the application while it is still pending
DELETE FROM applications
WHERE application_id = (SELECT application_b FROM demo)
  AND creator_id     = (SELECT creator_b FROM demo)
  AND status = 'pending'
RETURNING application_id, creator_id;

-- 13. UPDATE + DELETE · the brand edits a pending invitation, then could delete it:
UPDATE invitations i
SET offered_fee = 1400.00, message = 'Raised offer.'
FROM campaigns ca
WHERE i.invitation_id = (SELECT invitation_a FROM demo)
  AND ca.campaign_id = i.campaign_id AND ca.brand_id = (SELECT brand_id FROM demo)
  AND i.status = 'pending'
RETURNING i.invitation_id, i.offered_fee, i.message;
--     DELETE FROM invitations i USING campaigns ca
--     WHERE i.invitation_id = %(id)s AND ca.campaign_id = i.campaign_id
--       AND ca.brand_id = %(brand_id)s AND i.status = 'pending';
--     (not run here, because the invitation is accepted in step 14)

-- 14. UPDATE · the creator declines another pending invitation (FR-09, guarded update)
UPDATE invitations
SET status = 'declined', resolved_at = now()
WHERE invitation_id = (SELECT pending_inv FROM demo) AND status = 'pending'
RETURNING invitation_id, status, resolved_at;


-- ═══════════════════ ACCEPT an invitation (FR-09, NFR-05) ═══════════════════
-- In Flask these three statements run in ONE transaction ("with transaction():").
-- If any of them fails or step 15 changes 0 rows, everything is rolled back.

-- 15. Guarded update: only the invited creator, only while pending
UPDATE invitations
SET status = 'accepted', resolved_at = now()
WHERE invitation_id = (SELECT invitation_a FROM demo)
  AND creator_id    = (SELECT creator_a FROM demo)
  AND status = 'pending'
RETURNING invitation_id, status, resolved_at;

-- 16. Exactly one collaboration, agreed_fee copied from the accepted offer (Emir's table)
INSERT INTO collaborations (campaign_id, creator_id, invitation_id, agreed_fee)
SELECT campaign_id, creator_id, invitation_id, offered_fee
FROM invitations
WHERE invitation_id = (SELECT invitation_a FROM demo) AND status = 'accepted'
RETURNING collaboration_id, campaign_id, creator_id, application_id, invitation_id, agreed_fee;

-- 17. The pair's competing pending application is cancelled automatically
UPDATE applications
SET status = 'cancelled', resolved_at = now()
WHERE campaign_id = (SELECT campaign_id FROM demo) AND creator_id = (SELECT creator_a FROM demo)
  AND status = 'pending'
RETURNING application_id, status;

-- 18. Result: application cancelled, invitation accepted, one collaboration
SELECT 'application' AS request, application_id AS id, status FROM applications
WHERE application_id = (SELECT application_a FROM demo)
UNION ALL
SELECT 'invitation', invitation_id, status FROM invitations
WHERE invitation_id = (SELECT invitation_a FROM demo)
UNION ALL
SELECT 'collaboration', collaboration_id, status FROM collaborations
WHERE campaign_id = (SELECT campaign_id FROM demo) AND creator_id = (SELECT creator_a FROM demo);

-- 19. Now that a collaboration exists, the same apply statement as in step 1 adds 0 rows:
--     the NOT EXISTS (collaboration) guard blocks it (FR-06, rule 3).
INSERT INTO applications (campaign_id, creator_id, proposed_fee)
SELECT ca.campaign_id, d.creator_a, 1000.00
FROM demo d
JOIN campaigns ca ON ca.campaign_id = d.campaign_id
WHERE ca.status = 'open'
  AND NOT EXISTS (SELECT 1 FROM collaborations co
                  WHERE co.campaign_id = d.campaign_id AND co.creator_id = d.creator_a)
RETURNING application_id;                                -- (0 rows)

ROLLBACK;   -- leave the database unchanged
