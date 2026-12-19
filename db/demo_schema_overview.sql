-- Schema overview for the live demo (Milestone 4, demo part 3.1)
-- Read only: it changes nothing. Run on the seeded database:
--   psql -U postgres -d teamsql -f db/demo_schema_overview.sql
-- For one table in detail (columns, keys, checks, indexes, referencing tables) use psql's own
--   \d deliverables
-- Sections: 1 tables and rows, 2 constraints per table, 3 foreign keys (the ER relationships),
-- 4 CHECK and UNIQUE rules, 5 trigger and indexes, 6 data consistency checks (all must be 0).

\pset pager off

\echo
\echo '== 1. The 13 tables and their rows =='
SELECT 'users' AS table_name, COUNT(*) AS rows FROM users
UNION ALL SELECT 'brands',              COUNT(*) FROM brands
UNION ALL SELECT 'creators',            COUNT(*) FROM creators
UNION ALL SELECT 'niches',              COUNT(*) FROM niches
UNION ALL SELECT 'creator_niches',      COUNT(*) FROM creator_niches
UNION ALL SELECT 'campaigns',           COUNT(*) FROM campaigns
UNION ALL SELECT 'applications',        COUNT(*) FROM applications
UNION ALL SELECT 'invitations',         COUNT(*) FROM invitations
UNION ALL SELECT 'collaborations',      COUNT(*) FROM collaborations
UNION ALL SELECT 'deliverables',        COUNT(*) FROM deliverables
UNION ALL SELECT 'revision_requests',   COUNT(*) FROM revision_requests
UNION ALL SELECT 'payments',            COUNT(*) FROM payments
UNION ALL SELECT 'performance_metrics', COUNT(*) FROM performance_metrics;

\echo '== 2. Constraints per table (p = primary key, f = foreign key, u = unique, c = check) =='
SELECT c.relname AS table_name,
       COUNT(*) FILTER (WHERE k.contype = 'p') AS pk,
       COUNT(*) FILTER (WHERE k.contype = 'f') AS fk,
       COUNT(*) FILTER (WHERE k.contype = 'u') AS uniq,
       COUNT(*) FILTER (WHERE k.contype = 'c') AS checks
FROM pg_class c
JOIN pg_namespace n  ON n.oid = c.relnamespace AND n.nspname = 'public'
LEFT JOIN pg_constraint k ON k.conrelid = c.oid
WHERE c.relkind = 'r'
GROUP BY c.relname
ORDER BY c.relname;

\echo '== 3. Foreign keys: child -> parent and the ON DELETE rule =='
SELECT k.conrelid::regclass  AS child_table,
       k.confrelid::regclass AS parent_table,
       pg_get_constraintdef(k.oid) AS definition,
       CASE k.confdeltype WHEN 'c' THEN 'CASCADE' WHEN 'r' THEN 'RESTRICT' WHEN 'n' THEN 'SET NULL'
                          WHEN 'd' THEN 'SET DEFAULT' ELSE 'NO ACTION' END AS on_delete
FROM pg_constraint k
JOIN pg_namespace n ON n.oid = k.connamespace AND n.nspname = 'public'
WHERE k.contype = 'f'
ORDER BY 1::text, 2::text, k.conname;

\echo '== 4. CHECK and UNIQUE rules =='
SELECT k.conrelid::regclass AS table_name,
       CASE k.contype WHEN 'c' THEN 'CHECK' ELSE 'UNIQUE' END AS kind,
       k.conname AS name,
       pg_get_constraintdef(k.oid) AS definition
FROM pg_constraint k
JOIN pg_namespace n ON n.oid = k.connamespace AND n.nspname = 'public'
WHERE k.contype IN ('c', 'u')
ORDER BY 1::text, 2, k.conname;

\echo '== 5. Trigger and indexes =='
SELECT c.relname AS table_name, t.tgname AS trigger_name
FROM pg_trigger t
JOIN pg_class c ON c.oid = t.tgrelid
JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = 'public'
WHERE NOT t.tgisinternal
ORDER BY 1, 2;

SELECT tablename AS table_name, COUNT(*) AS indexes
FROM pg_indexes
WHERE schemaname = 'public'
GROUP BY tablename
ORDER BY tablename;

\echo '== 6. Data consistency across the modules (every count must be 0) =='
SELECT 'campaigns whose active and completed fees exceed the budget' AS rule, COUNT(*) AS violations
FROM (SELECT ca.campaign_id
      FROM campaigns ca
      JOIN collaborations co ON co.campaign_id = ca.campaign_id AND co.status <> 'cancelled'
      GROUP BY ca.campaign_id, ca.budget
      HAVING SUM(co.agreed_fee) > ca.budget) x
UNION ALL
SELECT 'collaborations whose paid and pending payments exceed the agreed fee', COUNT(*)
FROM (SELECT co.collaboration_id
      FROM collaborations co
      JOIN payments p ON p.collaboration_id = co.collaboration_id AND p.status IN ('paid', 'pending')
      GROUP BY co.collaboration_id, co.agreed_fee
      HAVING SUM(p.amount) > co.agreed_fee) x
UNION ALL
SELECT 'completed collaborations with a deliverable that is not approved', COUNT(*)
FROM collaborations co
WHERE co.status = 'completed'
  AND EXISTS (SELECT 1 FROM deliverables d
              WHERE d.collaboration_id = co.collaboration_id AND d.status <> 'approved')
UNION ALL
SELECT 'metric snapshots of deliverables that are not approved', COUNT(*)
FROM performance_metrics pm
JOIN deliverables d ON d.deliverable_id = pm.deliverable_id
WHERE d.status <> 'approved'
UNION ALL
SELECT 'metric snapshots dated before the approval day (Europe/Istanbul)', COUNT(*)
FROM performance_metrics pm
JOIN deliverables d ON d.deliverable_id = pm.deliverable_id
WHERE pm.measured_on < (d.approved_at AT TIME ZONE 'Europe/Istanbul')::date
UNION ALL
SELECT 'cumulative metric totals that go down from one snapshot to the next', COUNT(*)
FROM (SELECT views, likes, comments, clicks,
             LAG(views)    OVER w AS pv, LAG(likes)  OVER w AS pl,
             LAG(comments) OVER w AS pc, LAG(clicks) OVER w AS pk
      FROM performance_metrics
      WINDOW w AS (PARTITION BY deliverable_id ORDER BY measured_on)) s
WHERE views < pv OR likes < pl OR comments < pc OR clicks < pk;
