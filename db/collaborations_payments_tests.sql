-- Constraint tests for the tables collaborations and payments (owner: Emir Selim İslam).
-- 36 tests; 27-29 cover the Milestone 3 trigger rule (db/migrations/2026-12-10_payments_trigger.sql),
-- 30-33 and 36 the Milestone 4 guard triggers of schema.sql.
-- Prerequisite: schema.sql has been run (works with or without the seed data).
-- Run the whole file in pgAdmin (F5) or psql; the last statement shows the result table.
--
-- All test rows (users, brand, creators, niche, campaign, application, invitation, collaboration,
-- payments) are created inside one block that is rolled back at the end. This is necessary because
-- the trigger never lets anyone delete a 'paid' payment, so it could not be cleaned up otherwise.
-- Nothing is left in the database afterwards (only the id sequences move on).

-- Runs one statement and reports whether PostgreSQL accepted it. The EXCEPTION clause works like a
-- savepoint: a rejected statement is undone on its own and the tests go on.
CREATE OR REPLACE FUNCTION pg_temp.try(stmt text) RETURNS text AS $$
BEGIN
  EXECUTE stmt;
  RETURN 'ACCEPTED';
EXCEPTION WHEN OTHERS THEN
  RETURN 'REJECTED: ' || SQLERRM;
END $$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION pg_temp.run_collaboration_payment_tests()
RETURNS TABLE (nr int, operation text, expected text, actual text) AS $$
DECLARE
  b int; c int; c2 int; nid int; camp int; app int; app2 int; inv int; co int; co2 int;
  p_paid int; p_fail int; cnt int;
  lbl text[] := '{}'; exps text[] := '{}'; res text[] := '{}';
  k int := 0;
BEGIN
  BEGIN   -- everything in this block is rolled back at the end
    -- ── test data ──
    INSERT INTO users (email, password_hash, role) VALUES ('brand@emir-test.invalid', 'h', 'brand')
      RETURNING user_id INTO b;
    INSERT INTO brands (brand_id, company_name, industry) VALUES (b, 'Emir Test Brand', 'Testing');
    INSERT INTO users (email, password_hash, role) VALUES ('creator@emir-test.invalid', 'h', 'creator')
      RETURNING user_id INTO c;
    INSERT INTO creators (creator_id, display_name, main_platform) VALUES (c, 'Emir Test Creator', 'youtube');
    INSERT INTO users (email, password_hash, role) VALUES ('creator2@emir-test.invalid', 'h', 'creator')
      RETURNING user_id INTO c2;
    INSERT INTO creators (creator_id, display_name, main_platform) VALUES (c2, 'Second Test Creator', 'tiktok');
    INSERT INTO niches (name) VALUES ('emir_test_niche') RETURNING niche_id INTO nid;
    INSERT INTO campaigns (brand_id, niche_id, title, requirements, budget, start_date, end_date)
      VALUES (b, nid, 'Emir test campaign', 'Test', 5000, DATE '2026-12-01', DATE '2026-12-31')
      RETURNING campaign_id INTO camp;
    INSERT INTO applications (campaign_id, creator_id, proposed_fee, status, resolved_at)
      VALUES (camp, c, 1000, 'accepted', now()) RETURNING application_id INTO app;
    INSERT INTO applications (campaign_id, creator_id, proposed_fee)
      VALUES (camp, c2, 800) RETURNING application_id INTO app2;
    INSERT INTO invitations (campaign_id, creator_id, offered_fee, status, resolved_at)
      VALUES (camp, c, 1200, 'cancelled', now()) RETURNING invitation_id INTO inv;

    -- ── collaborations ──
    k := k + 1; lbl[k] := 'Collaboration without a source (no application, no invitation)'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('INSERT INTO collaborations (campaign_id, creator_id, agreed_fee) VALUES (%s, %s, 1000)', camp, c));

    k := k + 1; lbl[k] := 'Collaboration with both an application and an invitation'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('INSERT INTO collaborations (campaign_id, creator_id, application_id, invitation_id, agreed_fee) VALUES (%s, %s, %s, %s, 1000)', camp, c, app, inv));

    k := k + 1; lbl[k] := 'Source application of another creator'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('INSERT INTO collaborations (campaign_id, creator_id, application_id, agreed_fee) VALUES (%s, %s, %s, 1000)', camp, c2, app));

    k := k + 1; lbl[k] := 'Agreed fee of 0'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('INSERT INTO collaborations (campaign_id, creator_id, application_id, agreed_fee) VALUES (%s, %s, %s, 0)', camp, c, app));

    k := k + 1; lbl[k] := 'Valid collaboration from the accepted application'; exps[k] := 'ACCEPT';
    res[k] := pg_temp.try(format('INSERT INTO collaborations (campaign_id, creator_id, application_id, agreed_fee) VALUES (%s, %s, %s, 1000)', camp, c, app));
    SELECT collaboration_id INTO co FROM collaborations WHERE application_id = app;

    k := k + 1; lbl[k] := 'Second collaboration for the same campaign and creator'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('INSERT INTO collaborations (campaign_id, creator_id, invitation_id, agreed_fee) VALUES (%s, %s, %s, 1200)', camp, c, inv));

    k := k + 1; lbl[k] := 'Invalid collaboration status ''finished'''; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('UPDATE collaborations SET status = ''finished'', ended_at = now() WHERE collaboration_id = %s', co));

    k := k + 1; lbl[k] := 'Completed without an end time'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('UPDATE collaborations SET status = ''completed'' WHERE collaboration_id = %s', co));

    k := k + 1; lbl[k] := 'End time before the start time'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('UPDATE collaborations SET status = ''completed'', ended_at = created_at - interval ''1 day'' WHERE collaboration_id = %s', co));

    -- ── payments ──
    k := k + 1; lbl[k] := 'Payment amount of 0'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('INSERT INTO payments (collaboration_id, amount) VALUES (%s, 0)', co));

    k := k + 1; lbl[k] := 'Payment for a collaboration that does not exist'; exps[k] := 'REJECT';
    res[k] := pg_temp.try('INSERT INTO payments (collaboration_id, amount) VALUES (-1, 100)');

    k := k + 1; lbl[k] := 'Invalid payment status ''refunded'''; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('INSERT INTO payments (collaboration_id, amount, status) VALUES (%s, 100, ''refunded'')', co));

    k := k + 1; lbl[k] := 'Paid payment without paid_at'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('INSERT INTO payments (collaboration_id, amount, status) VALUES (%s, 100, ''paid'')', co));

    k := k + 1; lbl[k] := 'Pending payment with a paid_at time'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('INSERT INTO payments (collaboration_id, amount, paid_at) VALUES (%s, 100, now())', co));

    k := k + 1; lbl[k] := 'paid_at before recorded_at'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('INSERT INTO payments (collaboration_id, amount, status, paid_at) VALUES (%s, 100, ''paid'', now() - interval ''1 day'')', co));

    k := k + 1; lbl[k] := 'Record a pending payment of 300'; exps[k] := 'ACCEPT';
    res[k] := pg_temp.try(format('INSERT INTO payments (collaboration_id, amount, note) VALUES (%s, 300, ''test'')', co));
    SELECT max(payment_id) INTO p_paid FROM payments WHERE collaboration_id = co;

    k := k + 1; lbl[k] := 'Mark it paid (pending -> paid)'; exps[k] := 'ACCEPT';
    res[k] := pg_temp.try(format('UPDATE payments SET status = ''paid'', paid_at = now() WHERE payment_id = %s', p_paid));

    k := k + 1; lbl[k] := 'Change the amount of a paid payment (trigger)'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('UPDATE payments SET amount = 1 WHERE payment_id = %s', p_paid));

    k := k + 1; lbl[k] := 'Paid payment back to pending (trigger)'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('UPDATE payments SET status = ''pending'', paid_at = NULL WHERE payment_id = %s', p_paid));

    k := k + 1; lbl[k] := 'Delete a paid payment (trigger)'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('DELETE FROM payments WHERE payment_id = %s', p_paid));

    INSERT INTO payments (collaboration_id, amount) VALUES (co, 200) RETURNING payment_id INTO p_fail;
    k := k + 1; lbl[k] := 'Mark a pending payment failed'; exps[k] := 'ACCEPT';
    res[k] := pg_temp.try(format('UPDATE payments SET status = ''failed'' WHERE payment_id = %s', p_fail));

    k := k + 1; lbl[k] := 'Failed payment changed to paid (trigger)'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('UPDATE payments SET status = ''paid'', paid_at = now() WHERE payment_id = %s', p_fail));

    k := k + 1; lbl[k] := 'Delete a failed payment'; exps[k] := 'ACCEPT';
    res[k] := pg_temp.try(format('DELETE FROM payments WHERE payment_id = %s', p_fail));

    -- The cap "paid + pending <= agreed fee" spans rows, so it is not a constraint: the app's
    -- guarded INSERT (CRUD file, step 5b) checks it and inserts 0 rows when it would be exceeded.
    EXECUTE format('INSERT INTO payments (collaboration_id, amount)
                    SELECT co.collaboration_id, 900 FROM collaborations co
                    WHERE co.collaboration_id = %s
                      AND (SELECT COALESCE(SUM(amount), 0) FROM payments
                           WHERE collaboration_id = co.collaboration_id AND status IN (''paid'', ''pending''))
                          + 900 <= co.agreed_fee', co);
    GET DIAGNOSTICS cnt = ROW_COUNT;
    k := k + 1; lbl[k] := 'Guarded INSERT of 900 when 300 of 1000 is paid (app rule)'; exps[k] := 'REJECT';
    res[k] := CASE WHEN cnt = 0 THEN 'REJECTED: 0 rows inserted, paid + pending would exceed the agreed fee'
                   ELSE 'ACCEPTED' END;

    k := k + 1; lbl[k] := 'Delete a collaboration that has payments'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('DELETE FROM collaborations WHERE collaboration_id = %s', co));

    k := k + 1; lbl[k] := 'Delete the application a collaboration came from'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('DELETE FROM applications WHERE application_id = %s', app));

    -- Milestone 3: amount and collaboration of a pending payment are fixed (trigger)
    INSERT INTO payments (collaboration_id, amount) VALUES (co, 100) RETURNING payment_id INTO p_fail;
    k := k + 1; lbl[k] := 'Change the amount of a pending payment (trigger)'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('UPDATE payments SET amount = 5000 WHERE payment_id = %s', p_fail));

    UPDATE applications SET status = 'accepted', resolved_at = now() WHERE application_id = app2;
    INSERT INTO collaborations (campaign_id, creator_id, application_id, agreed_fee)
      VALUES (camp, c2, app2, 800) RETURNING collaboration_id INTO co2;
    k := k + 1; lbl[k] := 'Move a pending payment to another collaboration (trigger)'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('UPDATE payments SET collaboration_id = %s WHERE payment_id = %s', co2, p_fail));

    k := k + 1; lbl[k] := 'Change only the note of a pending payment'; exps[k] := 'ACCEPT';
    res[k] := pg_temp.try(format('UPDATE payments SET note = ''corrected note'' WHERE payment_id = %s', p_fail));

    -- Milestone 4: guard triggers (the same rules the application checks first)
    k := k + 1; lbl[k] := 'Payment of 900 when 300 paid + 100 pending of 1000 (guard)'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('INSERT INTO payments (collaboration_id, amount) VALUES (%s, 900)', co));

    k := k + 1; lbl[k] := 'Change the agreed fee of a collaboration (guard)'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('UPDATE collaborations SET agreed_fee = 5 WHERE collaboration_id = %s', co));

    SET CONSTRAINTS ALL IMMEDIATE;              -- run the commit-time guards after each statement
    k := k + 1; lbl[k] := 'Complete a collaboration without deliverables (guard)'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('UPDATE collaborations SET status = ''completed'', ended_at = now() WHERE collaboration_id = %s', co2));

    k := k + 1; lbl[k] := 'Cancel while a payment is still pending (guard)'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('UPDATE collaborations SET status = ''cancelled'', ended_at = now() WHERE collaboration_id = %s', co));

    UPDATE payments SET status = 'failed' WHERE payment_id = p_fail;     -- as the cancel route does
    k := k + 1; lbl[k] := 'Cancel the collaboration (status + ended_at)'; exps[k] := 'ACCEPT';
    res[k] := pg_temp.try(format('UPDATE collaborations SET status = ''cancelled'', ended_at = now() WHERE collaboration_id = %s', co));

    k := k + 1; lbl[k] := 'Cancelled back to active while ended_at is set'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('UPDATE collaborations SET status = ''active'' WHERE collaboration_id = %s', co));

    k := k + 1; lbl[k] := 'New pending payment on the cancelled collaboration (guard)'; exps[k] := 'REJECT';
    res[k] := pg_temp.try(format('INSERT INTO payments (collaboration_id, amount) VALUES (%s, 1)', co));

    RAISE EXCEPTION 'rollback the test data';
  EXCEPTION WHEN raise_exception THEN
    IF SQLERRM <> 'rollback the test data' THEN
      RAISE;                                   -- a real error in the test data: show it
    END IF;
  END;

  RETURN QUERY SELECT i, lbl[i], exps[i], res[i] FROM generate_subscripts(lbl, 1) AS i ORDER BY i;
END $$ LANGUAGE plpgsql;

SELECT nr AS "#", operation AS "Attempted operation", expected AS "Expected",
       CASE WHEN actual LIKE expected || 'ED%' THEN 'PASS' ELSE 'FAIL' END AS "Test",
       left(actual, 100) AS "Result"
FROM pg_temp.run_collaboration_payment_tests();
