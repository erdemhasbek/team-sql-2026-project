-- Run on a development database after schema.sql. All fixture rows are rolled back.
BEGIN;
CREATE TEMP TABLE results (test text, passed boolean) ON COMMIT DROP;
CREATE FUNCTION pg_temp.check_rejection(label text, stmt text, expected_state text) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  EXECUTE stmt;
  INSERT INTO results VALUES (label, false);
EXCEPTION WHEN OTHERS THEN
  INSERT INTO results VALUES (label, SQLSTATE = expected_state);
END $$;
DO $$
DECLARE cr int; br int; ni int; ca int; tag text := 'fixture-' || txid_current();
BEGIN
 INSERT INTO users(email,password_hash,role) VALUES(tag||'-creator@example.invalid','test-only','creator') RETURNING user_id INTO cr;
 INSERT INTO users(email,password_hash,role) VALUES(tag||'-brand@example.invalid','test-only','brand') RETURNING user_id INTO br;
 INSERT INTO creators(creator_id,display_name,main_platform,follower_count) VALUES(cr,'Fixture Creator','youtube',100);
 INSERT INTO brands(brand_id,company_name,industry) VALUES(br,'Fixture Brand','Testing');
 INSERT INTO niches(name) VALUES(tag) RETURNING niche_id INTO ni;
 INSERT INTO creator_niches VALUES(cr,ni);
 INSERT INTO campaigns(brand_id,niche_id,title,requirements,budget,start_date,end_date) VALUES(br,ni,'Fixture','Test',1000,current_date,current_date+10) RETURNING campaign_id INTO ca;
 INSERT INTO results VALUES ('Valid profile and campaign inserts',true);
 PERFORM pg_temp.check_rejection('Brand cannot have creator profile',format('INSERT INTO creators(creator_id,display_name,main_platform) VALUES(%s,%L,%L)',br,'Bad','youtube'),'23503');
 PERFORM pg_temp.check_rejection('Negative follower count',format('UPDATE creators SET follower_count=-1 WHERE creator_id=%s',cr),'23514');
 PERFORM pg_temp.check_rejection('Invalid platform',format('UPDATE creators SET main_platform=%L WHERE creator_id=%s','invalid',cr),'23514');
 PERFORM pg_temp.check_rejection('Duplicate creator niche',format('INSERT INTO creator_niches VALUES(%s,%s)',cr,ni),'23505');
 PERFORM pg_temp.check_rejection('Zero campaign budget',format('UPDATE campaigns SET budget=0 WHERE campaign_id=%s',ca),'23514');
 PERFORM pg_temp.check_rejection('Invalid campaign date range',format('UPDATE campaigns SET end_date=start_date-1 WHERE campaign_id=%s',ca),'23514');
 PERFORM pg_temp.check_rejection('Invalid campaign status',format('UPDATE campaigns SET status=%L WHERE campaign_id=%s','invalid',ca),'23514');
 PERFORM pg_temp.check_rejection('Creator cannot own campaign',format('UPDATE campaigns SET brand_id=%s WHERE campaign_id=%s',cr,ca),'23503');
 INSERT INTO applications(campaign_id,creator_id,proposed_fee) VALUES(ca,cr,100);
 PERFORM pg_temp.check_rejection('Campaign with application cannot be deleted',format('DELETE FROM campaigns WHERE campaign_id=%s',ca),'23503');
 UPDATE campaigns SET status='closed' WHERE campaign_id=ca;
 INSERT INTO results SELECT 'Valid campaign status update', status='closed' FROM campaigns WHERE campaign_id=ca;
END $$;
SELECT * FROM results ORDER BY test;
DO $$ BEGIN IF EXISTS (SELECT 1 FROM results WHERE NOT passed) THEN RAISE EXCEPTION 'Constraint test failed'; END IF; END $$;
ROLLBACK;
