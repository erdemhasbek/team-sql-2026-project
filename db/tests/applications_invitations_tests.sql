-- Constraint tests for the tables applications and invitations (owner: Erdem Hasbek).
-- Requirements: FR-06 – FR-09; the collaboration source checks back FR-07 / FR-09.
-- Run on a development database after schema.sql (seed data is not needed):
--   psql -d teamsql -f db/tests/applications_invitations_tests.sql
-- Every test row is created inside one transaction that ends with ROLLBACK,
-- so nothing stays in the database.
-- Output: one row per test with the expected and the actual result.
-- The last statement raises an error if any test did not behave as expected.

BEGIN;

CREATE TEMP TABLE results (
  no       int,
  test     text,
  expected text,
  actual   text,
  passed   boolean
) ON COMMIT DROP;

-- Runs one statement that must be rejected and records which constraint rejected it.
CREATE FUNCTION pg_temp.expect_reject(n int, label text, stmt text, expected_state text)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
  constraint_name text;
BEGIN
  EXECUTE stmt;
  INSERT INTO results VALUES (n, label, 'REJECT (' || expected_state || ')', 'ACCEPTED', false);
EXCEPTION WHEN OTHERS THEN
  GET STACKED DIAGNOSTICS constraint_name = CONSTRAINT_NAME;
  INSERT INTO results VALUES (
    n, label, 'REJECT (' || expected_state || ')',
    'REJECTED: ' || SQLSTATE || ' ' || COALESCE(NULLIF(constraint_name, ''), SQLERRM),
    SQLSTATE = expected_state);
END $$;

-- Runs one statement that must succeed and change exactly the given number of rows.
CREATE FUNCTION pg_temp.expect_rows(n int, label text, stmt text, expected_rows int)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
  changed int;
BEGIN
  EXECUTE stmt;
  GET DIAGNOSTICS changed = ROW_COUNT;
  INSERT INTO results VALUES (
    n, label, 'ACCEPT (' || expected_rows || ' row)',
    'ACCEPTED (' || changed || ' row)', changed = expected_rows);
EXCEPTION WHEN OTHERS THEN
  INSERT INTO results VALUES (n, label, 'ACCEPT (' || expected_rows || ' row)',
                              'REJECTED: ' || SQLSTATE, false);
END $$;

DO $$
DECLARE
  tag  text := 'aitest-' || txid_current();
  cr   int;  -- creator
  cr2  int;  -- second creator
  br   int;  -- brand
  ni   int;
  ca   int;  -- campaign
  ca2  int;  -- second campaign of the same brand
  app  int;
  inv  int;
BEGIN
  -- Fixtures: one brand with two campaigns, two creators.
  INSERT INTO users (email, password_hash, role) VALUES (tag || '-brand@example.invalid', 'test-only', 'brand')
    RETURNING user_id INTO br;
  INSERT INTO users (email, password_hash, role) VALUES (tag || '-creator@example.invalid', 'test-only', 'creator')
    RETURNING user_id INTO cr;
  INSERT INTO users (email, password_hash, role) VALUES (tag || '-creator2@example.invalid', 'test-only', 'creator')
    RETURNING user_id INTO cr2;
  INSERT INTO brands (brand_id, company_name, industry) VALUES (br, 'Test Brand', 'Technology');
  INSERT INTO creators (creator_id, display_name, main_platform) VALUES (cr, 'Test Creator', 'youtube'),
                                                                        (cr2, 'Test Creator 2', 'tiktok');
  INSERT INTO niches (name) VALUES (tag) RETURNING niche_id INTO ni;
  INSERT INTO campaigns (brand_id, niche_id, title, requirements, budget, start_date, end_date)
    VALUES (br, ni, 'Test campaign', 'Test', 5000, current_date, current_date + 30) RETURNING campaign_id INTO ca;
  INSERT INTO campaigns (brand_id, niche_id, title, requirements, budget, start_date, end_date)
    VALUES (br, ni, 'Second campaign', 'Test', 5000, current_date, current_date + 30) RETURNING campaign_id INTO ca2;

  -- ── applications ────────────────────────────────────────────────────────
  PERFORM pg_temp.expect_rows(1, 'Valid application (pending, no resolved_at)',
    format('INSERT INTO applications (campaign_id, creator_id, proposed_fee) VALUES (%s, %s, 1500)', ca, cr), 1);
  SELECT application_id INTO app FROM applications WHERE campaign_id = ca AND creator_id = cr;

  PERFORM pg_temp.expect_reject(2, 'Second application for the same campaign-creator pair',
    format('INSERT INTO applications (campaign_id, creator_id, proposed_fee) VALUES (%s, %s, 900)', ca, cr), '23505');
  PERFORM pg_temp.expect_reject(3, 'Application with proposed_fee = 0',
    format('INSERT INTO applications (campaign_id, creator_id, proposed_fee) VALUES (%s, %s, 0)', ca, cr2), '23514');
  PERFORM pg_temp.expect_reject(4, 'Application status outside the allowed list',
    format('UPDATE applications SET status = %L, resolved_at = now() WHERE application_id = %s', 'approved', app), '23514');
  PERFORM pg_temp.expect_reject(5, 'Pending application with a resolved_at time',
    format('UPDATE applications SET resolved_at = now() WHERE application_id = %s', app), '23514');
  PERFORM pg_temp.expect_reject(6, 'Rejected application without a resolved_at time',
    format('UPDATE applications SET status = %L WHERE application_id = %s', 'rejected', app), '23514');
  PERFORM pg_temp.expect_reject(7, 'resolved_at earlier than created_at',
    format('UPDATE applications SET status = %L, resolved_at = created_at - interval %L WHERE application_id = %s',
           'rejected', '1 day', app), '23514');
  PERFORM pg_temp.expect_reject(8, 'Application to a campaign that does not exist',
    format('INSERT INTO applications (campaign_id, creator_id, proposed_fee) VALUES (%s, %s, 100)', -1, cr2), '23503');
  PERFORM pg_temp.expect_reject(9, 'Application by a brand account (not a creator)',
    format('INSERT INTO applications (campaign_id, creator_id, proposed_fee) VALUES (%s, %s, 100)', ca, br), '23503');

  -- ── invitations ─────────────────────────────────────────────────────────
  PERFORM pg_temp.expect_rows(10, 'Valid invitation for a pair that already has an application',
    format('INSERT INTO invitations (campaign_id, creator_id, offered_fee) VALUES (%s, %s, 1400)', ca, cr), 1);
  SELECT invitation_id INTO inv FROM invitations WHERE campaign_id = ca AND creator_id = cr;

  PERFORM pg_temp.expect_reject(11, 'Second invitation for the same campaign-creator pair',
    format('INSERT INTO invitations (campaign_id, creator_id, offered_fee) VALUES (%s, %s, 1000)', ca, cr), '23505');
  PERFORM pg_temp.expect_reject(12, 'Invitation with a negative offered_fee',
    format('INSERT INTO invitations (campaign_id, creator_id, offered_fee) VALUES (%s, %s, -50)', ca, cr2), '23514');
  PERFORM pg_temp.expect_reject(13, 'Invitation status ''rejected'' (only applications use it)',
    format('UPDATE invitations SET status = %L, resolved_at = now() WHERE invitation_id = %s', 'rejected', inv), '23514');

  -- ── acceptance and the collaboration source ────────────────────────────
  PERFORM pg_temp.expect_rows(14, 'Guarded accept: pending -> accepted',
    format('UPDATE applications SET status = %L, resolved_at = now() WHERE application_id = %s AND status = %L',
           'accepted', app, 'pending'), 1);
  PERFORM pg_temp.expect_rows(15, 'Guarded accept again: accepted is final, 0 rows change',
    format('UPDATE applications SET status = %L, resolved_at = now() WHERE application_id = %s AND status = %L',
           'accepted', app, 'pending'), 0);
  PERFORM pg_temp.expect_reject(16, 'Collaboration with both an application and an invitation as source',
    format('INSERT INTO collaborations (campaign_id, creator_id, application_id, invitation_id, agreed_fee)
            VALUES (%s, %s, %s, %s, 1500)', ca, cr, app, inv), '23514');
  PERFORM pg_temp.expect_reject(17, 'Collaboration whose source application belongs to another campaign',
    format('INSERT INTO collaborations (campaign_id, creator_id, application_id, agreed_fee)
            VALUES (%s, %s, %s, 1500)', ca2, cr, app), '23503');
  PERFORM pg_temp.expect_rows(18, 'Valid collaboration from the accepted application',
    format('INSERT INTO collaborations (campaign_id, creator_id, application_id, agreed_fee)
            VALUES (%s, %s, %s, 1500)', ca, cr, app), 1);
  PERFORM pg_temp.expect_reject(19, 'Second collaboration for the pair from its pending invitation (guard)',
    format('INSERT INTO collaborations (campaign_id, creator_id, invitation_id, agreed_fee)
            VALUES (%s, %s, %s, 1400)', ca, cr, inv), 'P0001');
  PERFORM pg_temp.expect_reject(20, 'Delete the accepted application of a collaboration (guard)',
    format('DELETE FROM applications WHERE application_id = %s', app), 'P0001');
  PERFORM pg_temp.expect_rows(21, 'Cancel the pair''s other pending request (invitation)',
    format('UPDATE invitations SET status = %L, resolved_at = now() WHERE campaign_id = %s AND creator_id = %s AND status = %L',
           'cancelled', ca, cr, 'pending'), 1);

  -- ── Milestone 4 guard triggers (trg_guard_application / trg_guard_invitation) ─────
  PERFORM pg_temp.expect_reject(22, 'Change the fee of an accepted application (guard)',
    format('UPDATE applications SET proposed_fee = 100 WHERE application_id = %s', app), 'P0001');
  PERFORM pg_temp.expect_reject(23, 'Application with a fee above the campaign budget (guard)',
    format('INSERT INTO applications (campaign_id, creator_id, proposed_fee) VALUES (%s, %s, 6000)', ca, cr2), 'P0001');
  UPDATE campaigns SET status = 'closed' WHERE campaign_id = ca2;
  PERFORM pg_temp.expect_reject(24, 'Pending invitation to a closed campaign (guard)',
    format('INSERT INTO invitations (campaign_id, creator_id, offered_fee) VALUES (%s, %s, 100)', ca2, cr2), 'P0001');
END $$;

SELECT no, test, expected, actual, CASE WHEN passed THEN 'PASS' ELSE 'FAIL' END AS result
FROM results
ORDER BY no;

SELECT count(*) FILTER (WHERE passed) || ' / ' || count(*) || ' tests passed' AS summary FROM results;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM results WHERE NOT passed) THEN
    RAISE EXCEPTION 'applications / invitations constraint test failed';
  END IF;
END $$;

ROLLBACK;
