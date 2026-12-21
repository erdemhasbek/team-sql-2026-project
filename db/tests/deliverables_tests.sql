-- Constraint tests for deliverables, revision_requests and performance_metrics
-- (owner: Alperen Sağlam). Run on a development database after schema.sql:
--     psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/tests/deliverables_tests.sql
-- Every fixture row is created inside one transaction and rolled back at the end,
-- so no existing row is touched (sequences may advance).
BEGIN;
CREATE TEMP TABLE results (n int, test text, expected text, passed boolean, detail text) ON COMMIT DROP;

-- Runs stmt; passes if it is rejected with the expected SQLSTATE.
CREATE FUNCTION pg_temp.expect_reject(n int, label text, stmt text, expected_state text) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
  EXECUTE stmt;
  INSERT INTO results VALUES (n, label, 'REJECT ' || expected_state, false, 'accepted');
EXCEPTION WHEN OTHERS THEN
  INSERT INTO results VALUES (n, label, 'REJECT ' || expected_state, SQLSTATE = expected_state,
                              SQLSTATE || ': ' || left(SQLERRM, 70));
END $$;

-- Runs stmt; passes if it succeeds.
CREATE FUNCTION pg_temp.expect_accept(n int, label text, stmt text) RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
  EXECUTE stmt;
  INSERT INTO results VALUES (n, label, 'ACCEPT', true, 'ok');
EXCEPTION WHEN OTHERS THEN
  INSERT INTO results VALUES (n, label, 'ACCEPT', false, SQLSTATE || ': ' || left(SQLERRM, 70));
END $$;

DO $$
DECLARE
  tag text := 'alperen-fixture-' || txid_current();
  br int; cr int; ni int; ca int; ap int; co int; d_pending int; d_approved int;
BEGIN
  -- Fixture: brand, creator, campaign, accepted application, active collaboration
  INSERT INTO users(email, password_hash, role) VALUES (tag || '-brand@example.invalid', 'test-only', 'brand')
    RETURNING user_id INTO br;
  INSERT INTO users(email, password_hash, role) VALUES (tag || '-creator@example.invalid', 'test-only', 'creator')
    RETURNING user_id INTO cr;
  INSERT INTO brands(brand_id, company_name, industry) VALUES (br, 'Fixture Brand', 'Testing');
  INSERT INTO creators(creator_id, display_name, main_platform, follower_count) VALUES (cr, 'Fixture Creator', 'youtube', 1000);
  INSERT INTO niches(name) VALUES (tag) RETURNING niche_id INTO ni;
  INSERT INTO campaigns(brand_id, niche_id, title, requirements, budget, start_date, end_date)
    VALUES (br, ni, 'Fixture campaign', 'Test', 5000, current_date, current_date + 30) RETURNING campaign_id INTO ca;
  INSERT INTO applications(campaign_id, creator_id, proposed_fee, status, resolved_at)
    VALUES (ca, cr, 1000, 'accepted', now()) RETURNING application_id INTO ap;
  INSERT INTO collaborations(campaign_id, creator_id, application_id, agreed_fee)
    VALUES (ca, cr, ap, 1000) RETURNING collaboration_id INTO co;

  -- deliverables
  PERFORM pg_temp.expect_accept(1, 'Define a pending deliverable (no URL, no submitted_at)',
    format('INSERT INTO deliverables(collaboration_id, title, due_date) VALUES (%s, %L, current_date + 7)', co, 'D1'));
  SELECT deliverable_id INTO d_pending FROM deliverables WHERE collaboration_id = co AND title = 'D1';

  PERFORM pg_temp.expect_reject(2, 'Deliverable for a non-existent collaboration',
    'INSERT INTO deliverables(collaboration_id, title, due_date) VALUES (-1, ''X'', current_date)', '23503');
  PERFORM pg_temp.expect_reject(3, 'Pending deliverable that already has a content URL',
    format('UPDATE deliverables SET content_url = %L WHERE deliverable_id = %s', 'https://x.example/p', d_pending), '23514');
  PERFORM pg_temp.expect_reject(4, 'Submitted deliverable without content URL',
    format('UPDATE deliverables SET status = %L, submitted_at = now() WHERE deliverable_id = %s', 'submitted', d_pending), '23514');
  PERFORM pg_temp.expect_reject(5, 'Invalid deliverable status',
    format('UPDATE deliverables SET status = %L WHERE deliverable_id = %s', 'done', d_pending), '23514');
  PERFORM pg_temp.expect_accept(8, 'Submit the deliverable (pending -> submitted)',
    format('UPDATE deliverables SET status = %L, content_url = %L, submitted_at = now() WHERE deliverable_id = %s',
           'submitted', 'https://x.example/p', d_pending));

  -- after the submit: submitted -> approved needs approved_at >= submitted_at (CHECK)
  PERFORM pg_temp.expect_reject(6, 'Approved deliverable without approved_at',
    format('UPDATE deliverables SET status = %L, content_url = %L, submitted_at = now() WHERE deliverable_id = %s',
           'approved', 'https://x.example/p', d_pending), '23514');
  PERFORM pg_temp.expect_reject(7, 'approved_at earlier than submitted_at',
    format('UPDATE deliverables SET status = %L, content_url = %L, submitted_at = now(), approved_at = now() - interval ''1 day'' WHERE deliverable_id = %s',
           'approved', 'https://x.example/p', d_pending), '23514');
  -- revision_requests
  PERFORM pg_temp.expect_reject(9, 'Revision request without feedback',
    format('INSERT INTO revision_requests(deliverable_id, feedback) VALUES (%s, NULL)', d_pending), '23502');
  PERFORM pg_temp.expect_accept(10, 'Revision request (status + history row)',
    format('UPDATE deliverables SET status = %L WHERE deliverable_id = %s; INSERT INTO revision_requests(deliverable_id, feedback) VALUES (%s, %L)',
           'revision_requested', d_pending, d_pending, 'Please add the discount code'));

  -- performance_metrics need an approved deliverable
  INSERT INTO deliverables(collaboration_id, title, due_date, content_url, status, submitted_at, approved_at)
    VALUES (co, 'D2', current_date, 'https://x.example/q', 'approved', now() - interval '2 days', now() - interval '1 day')
    RETURNING deliverable_id INTO d_approved;
  PERFORM pg_temp.expect_accept(11, 'Metric snapshot for an approved deliverable',
    format('INSERT INTO performance_metrics(deliverable_id, measured_on, views, likes, comments, clicks) VALUES (%s, current_date, 500, 40, 5, 12)', d_approved));
  PERFORM pg_temp.expect_reject(12, 'Second snapshot for the same day',
    format('INSERT INTO performance_metrics(deliverable_id, measured_on, views) VALUES (%s, current_date, 600)', d_approved), '23505');
  PERFORM pg_temp.expect_reject(13, 'Negative views',
    format('INSERT INTO performance_metrics(deliverable_id, measured_on, views) VALUES (%s, current_date - 1, -5)', d_approved), '23514');
  PERFORM pg_temp.expect_accept(14, 'Views above the INTEGER range (BIGINT)',
    format('INSERT INTO performance_metrics(deliverable_id, measured_on, views, likes, comments, clicks) VALUES (%s, current_date + 1, 5000000000, 40, 5, 12)', d_approved));
  PERFORM pg_temp.expect_reject(15, 'Delete an approved deliverable that has metrics (guard; FK RESTRICT too)',
    format('DELETE FROM deliverables WHERE deliverable_id = %s', d_approved), 'P0001');

  -- A deliverable that was submitted cannot be deleted, so its revision history stays (guard)
  PERFORM pg_temp.expect_reject(16, 'Delete a deliverable that was already submitted (guard)',
    format('DELETE FROM deliverables WHERE deliverable_id = %s', d_pending), 'P0001');
  INSERT INTO results
    SELECT 17, 'Its revision history is still there', 'ACCEPT', count(*) = 1, count(*) || ' row(s)'
    FROM revision_requests WHERE deliverable_id = d_pending;

  -- Milestone 4 guard triggers
  PERFORM pg_temp.expect_reject(18, 'Approved deliverable back to submitted (guard)',
    format('UPDATE deliverables SET status = %L, approved_at = NULL WHERE deliverable_id = %s', 'submitted', d_approved), 'P0001');
  PERFORM pg_temp.expect_reject(19, 'Snapshot lower than on an earlier day (guard)',
    format('INSERT INTO performance_metrics(deliverable_id, measured_on, views) VALUES (%s, current_date + 2, 100)', d_approved), 'P0001');
  PERFORM pg_temp.expect_reject(20, 'Snapshot for a deliverable that is not approved (guard)',
    format('INSERT INTO performance_metrics(deliverable_id, measured_on, views) VALUES (%s, current_date, 1)', d_pending), 'P0001');
END $$;

SELECT n AS "#", test AS "Attempted operation", expected AS "Expected",
       CASE WHEN passed THEN 'PASS' ELSE 'FAIL' END AS "Result", detail AS "Detail"
FROM results ORDER BY n;
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM results WHERE NOT passed) THEN RAISE EXCEPTION 'Constraint test failed'; END IF;
END $$;
ROLLBACK;
