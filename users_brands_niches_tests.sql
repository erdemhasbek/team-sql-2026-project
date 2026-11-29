-- Constraint tests for the tables users, brands and niches (owner: Derya Karadeniz).
-- Prerequisite: schema.sql has been run. Run this whole file in pgAdmin (F5) or psql.
-- It only touches rows it creates itself (e-mails ending in @derya-test.invalid and the
-- niche 'derya_test_niche'), and it deletes them before showing the result table.
-- No other table is changed and no existing row is touched.

DROP TABLE IF EXISTS pg_temp.t;
CREATE TEMP TABLE t(n int, label text, expected text, result text);

-- Remove leftovers of an earlier interrupted run
DELETE FROM users  WHERE email LIKE '%@derya-test.invalid';
DELETE FROM niches WHERE name = 'derya_test_niche';

-- Test data: one admin, one brand (with profile), one creator
INSERT INTO users(email,password_hash,role) VALUES
 ('admin@derya-test.invalid',   '$2b$12$aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','admin'),
 ('brand@derya-test.invalid',   '$2b$12$aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','brand'),
 ('creator@derya-test.invalid', '$2b$12$aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','creator');
INSERT INTO brands(brand_id,company_name,industry)
 SELECT user_id,'Test Brand','Testing' FROM users WHERE email='brand@derya-test.invalid';
INSERT INTO niches(name) VALUES ('derya_test_niche');

CREATE OR REPLACE FUNCTION pg_temp.try(n int, label text, expected text, stmt text) RETURNS void AS $$
BEGIN
  EXECUTE stmt;
  INSERT INTO t VALUES (n,label,expected,'ACCEPTED');
EXCEPTION WHEN OTHERS THEN
  INSERT INTO t VALUES (n,label,expected,'REJECTED: '||SQLERRM);
END $$ LANGUAGE plpgsql;

SELECT pg_temp.try(1,'Brand profile for a creator user','REJECT',
  $q$INSERT INTO brands(brand_id,company_name,industry)
     SELECT user_id,'X','Y' FROM users WHERE email='creator@derya-test.invalid'$q$);
SELECT pg_temp.try(2,'Brand profile for an admin user','REJECT',
  $q$INSERT INTO brands(brand_id,company_name,industry)
     SELECT user_id,'X','Y' FROM users WHERE email='admin@derya-test.invalid'$q$);
SELECT pg_temp.try(3,'Change the role of a user who has a brand profile','REJECT',
  $q$UPDATE users SET role='creator' WHERE email='brand@derya-test.invalid'$q$);
SELECT pg_temp.try(4,'E-mail with upper-case letters','REJECT',
  $q$INSERT INTO users(email,password_hash,role) VALUES ('Upper@derya-test.invalid','h','creator')$q$);
SELECT pg_temp.try(5,'Duplicate e-mail','REJECT',
  $q$INSERT INTO users(email,password_hash,role) VALUES ('creator@derya-test.invalid','h','creator')$q$);
SELECT pg_temp.try(6,'Invalid role','REJECT',
  $q$INSERT INTO users(email,password_hash,role) VALUES ('role@derya-test.invalid','h','superadmin')$q$);
SELECT pg_temp.try(7,'Invalid status','REJECT',
  $q$UPDATE users SET status='banned' WHERE email='creator@derya-test.invalid'$q$);
SELECT pg_temp.try(8,'Duplicate niche name','REJECT',
  $q$INSERT INTO niches(name) VALUES ('derya_test_niche')$q$);
SELECT pg_temp.try(9,'Suspend an account (FR-16)','ACCEPT',
  $q$UPDATE users SET status='suspended' WHERE email='creator@derya-test.invalid'$q$);
SELECT pg_temp.try(10,'Delete a brand user: profile is deleted too (CASCADE)','ACCEPT',
  $q$DELETE FROM users WHERE email='brand@derya-test.invalid'$q$);

-- Extra check: the brand profile really disappeared with its user (0 rows expected)
INSERT INTO t
SELECT 11, 'Brand profile left after its user was deleted', 'ACCEPT',
       CASE WHEN count(*) = 0 THEN 'ACCEPTED (0 rows left)' ELSE 'FAILED: profile still exists' END
FROM brands WHERE company_name = 'Test Brand';

-- Clean up everything this file created
DELETE FROM users  WHERE email LIKE '%@derya-test.invalid';
DELETE FROM niches WHERE name = 'derya_test_niche';

SELECT n AS "#", label AS "Attempted operation", expected AS "Expected", left(result,95) AS "Result"
FROM t ORDER BY n;
