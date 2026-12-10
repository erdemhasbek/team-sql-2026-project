-- Q-05 · Campaign report of one brand (owner: Emir Selim İslam)
-- Requirements: FR-15 (a brand sees campaign engagement, collaborations, committed fees and paid
--               amounts), FR-13 (payments); used by GET /reports/campaigns
-- Tables: campaigns, collaborations, payments, deliverables, performance_metrics
-- Techniques: four CTEs (WITH), DISTINCT ON (latest snapshot per deliverable), LEFT JOIN, aggregate
--             FILTER, COALESCE, NULLIF, GROUP BY the primary key, window functions (SUM/COUNT ... OVER ())
--             for totals over all campaigns while LIMIT/OFFSET returns one page of 20 (NFR-06)
--
-- One row per campaign of the brand:
--   collaborations      collaborations that are not cancelled (active + completed)
--   cancelled           cancelled collaborations
--   committed           agreed fees of the non-cancelled collaborations
--   paid / pending      payments with that status (paid also counts money already paid on a
--                       collaboration that was cancelled later: it really left the brand's account)
--   outstanding         agreed_fee - paid, summed over non-cancelled collaborations (still owed)
--   uncommitted_budget  budget - committed (negative = over budget)
--   views, likes, comments, clicks  from the LATEST cumulative snapshot of each approved deliverable;
--                       snapshots are cumulative, so they are never summed over days
--   engagement_rate     (likes + comments) / views, in percent
--
-- Changes from Milestone 2: the 'cancelled' column, the engagement part (FR-15 asks for engagement;
-- DR-13 lists "engagement totals") and the window-function totals for pagination.
-- Example brand: brand_id 87 = brand82@example.com. In Flask the brand is %(brand_id)s.

WITH pay AS (                 -- one row per collaboration, so no collaboration is counted twice
    SELECT collaboration_id,
           SUM(amount) FILTER (WHERE status = 'paid')    AS paid,
           SUM(amount) FILTER (WHERE status = 'pending') AS pending
    FROM payments
    GROUP BY collaboration_id
),
latest AS (                   -- latest cumulative snapshot of each deliverable (never summed over days)
    SELECT DISTINCT ON (pm.deliverable_id)
           co.campaign_id, pm.views, pm.likes, pm.comments, pm.clicks
    FROM performance_metrics pm
    JOIN deliverables d    ON d.deliverable_id = pm.deliverable_id
    JOIN collaborations co ON co.collaboration_id = d.collaboration_id
    JOIN campaigns ca      ON ca.campaign_id = co.campaign_id
    WHERE ca.brand_id = 87
    ORDER BY pm.deliverable_id, pm.measured_on DESC
),
engagement AS (
    SELECT campaign_id, SUM(views) AS views, SUM(likes) AS likes,
           SUM(comments) AS comments, SUM(clicks) AS clicks
    FROM latest
    GROUP BY campaign_id
),
finance AS (
    SELECT ca.campaign_id, ca.title, ca.status, ca.budget,
           COUNT(co.collaboration_id) FILTER (WHERE co.status <> 'cancelled')      AS collaborations,
           COUNT(co.collaboration_id) FILTER (WHERE co.status = 'cancelled')       AS cancelled,
           COALESCE(SUM(co.agreed_fee) FILTER (WHERE co.status <> 'cancelled'), 0) AS committed,
           COALESCE(SUM(p.paid), 0)                                                AS paid,
           COALESCE(SUM(p.pending), 0)                                             AS pending,
           COALESCE(SUM(co.agreed_fee - COALESCE(p.paid, 0))
                    FILTER (WHERE co.status <> 'cancelled'), 0)                    AS outstanding
    FROM campaigns ca
    LEFT JOIN collaborations co ON co.campaign_id = ca.campaign_id
    LEFT JOIN pay p             ON p.collaboration_id = co.collaboration_id
    WHERE ca.brand_id = 87
    GROUP BY ca.campaign_id
)
SELECT f.campaign_id, f.title, f.status, f.budget, f.collaborations, f.cancelled,
       f.committed, f.paid, f.pending, f.outstanding,
       f.budget - f.committed                                           AS uncommitted_budget,
       COALESCE(e.views, 0) AS views, COALESCE(e.likes, 0) AS likes,
       COALESCE(e.comments, 0) AS comments, COALESCE(e.clicks, 0) AS clicks,
       ROUND(100.0 * (e.likes + e.comments) / NULLIF(e.views, 0), 2)   AS engagement_rate,
       COUNT(*) OVER ()                                                 AS total_campaigns,
       SUM(f.budget) OVER ()                                            AS total_budget,
       SUM(f.collaborations) OVER ()                                    AS total_collaborations,
       SUM(f.cancelled) OVER ()                                         AS total_cancelled,
       SUM(f.committed) OVER ()                                         AS total_committed,
       SUM(f.paid) OVER ()                                              AS total_paid,
       SUM(f.pending) OVER ()                                           AS total_pending,
       SUM(f.outstanding) OVER ()                                       AS total_outstanding,
       SUM(f.budget - f.committed) OVER ()                              AS total_uncommitted,
       SUM(COALESCE(e.views, 0)) OVER ()                                AS total_views,
       SUM(COALESCE(e.likes, 0) + COALESCE(e.comments, 0)) OVER ()      AS total_interactions,
       SUM(COALESCE(e.clicks, 0)) OVER ()                               AS total_clicks
FROM finance f
LEFT JOIN engagement e ON e.campaign_id = f.campaign_id
ORDER BY f.outstanding DESC, f.campaign_id
LIMIT 20 OFFSET 0;

-- ── Verification 1: money totals equal the base tables (both rows must be equal) ─────────
WITH pay AS (
    SELECT collaboration_id,
           SUM(amount) FILTER (WHERE status = 'paid')    AS paid,
           SUM(amount) FILTER (WHERE status = 'pending') AS pending
    FROM payments GROUP BY collaboration_id
),
report AS (
    SELECT COUNT(co.collaboration_id) FILTER (WHERE co.status <> 'cancelled')      AS collaborations,
           COALESCE(SUM(co.agreed_fee) FILTER (WHERE co.status <> 'cancelled'), 0) AS committed,
           COALESCE(SUM(p.paid), 0) AS paid, COALESCE(SUM(p.pending), 0) AS pending
    FROM campaigns ca
    LEFT JOIN collaborations co ON co.campaign_id = ca.campaign_id
    LEFT JOIN pay p             ON p.collaboration_id = co.collaboration_id
    WHERE ca.brand_id = 87
    GROUP BY ca.campaign_id
)
SELECT 'sum of Q-05 rows' AS source, SUM(collaborations) AS collaborations, SUM(committed) AS committed,
       SUM(paid) AS paid, SUM(pending) AS pending
FROM report
UNION ALL
SELECT 'base tables directly',
       (SELECT COUNT(*)        FROM collaborations co JOIN campaigns ca USING (campaign_id)
        WHERE ca.brand_id = 87 AND co.status <> 'cancelled'),
       (SELECT SUM(agreed_fee) FROM collaborations co JOIN campaigns ca USING (campaign_id)
        WHERE ca.brand_id = 87 AND co.status <> 'cancelled'),
       (SELECT SUM(p.amount)   FROM payments p JOIN collaborations co USING (collaboration_id)
        JOIN campaigns ca USING (campaign_id) WHERE ca.brand_id = 87 AND p.status = 'paid'),
       (SELECT SUM(p.amount)   FROM payments p JOIN collaborations co USING (collaboration_id)
        JOIN campaigns ca USING (campaign_id) WHERE ca.brand_id = 87 AND p.status = 'pending');


-- ── Verification 2: engagement totals, computed a second way (correlated MAX subquery) ────
-- DISTINCT ON in Q-05 and MAX(measured_on) here must pick the same latest snapshots.
SELECT 'Q-05 engagement (DISTINCT ON)' AS source, SUM(views) AS views, SUM(likes + comments) AS interactions,
       SUM(clicks) AS clicks
FROM (SELECT DISTINCT ON (pm.deliverable_id) pm.views, pm.likes, pm.comments, pm.clicks
      FROM performance_metrics pm
      JOIN deliverables d    ON d.deliverable_id = pm.deliverable_id
      JOIN collaborations co ON co.collaboration_id = d.collaboration_id
      JOIN campaigns ca      ON ca.campaign_id = co.campaign_id
      WHERE ca.brand_id = 87
      ORDER BY pm.deliverable_id, pm.measured_on DESC) x
UNION ALL
SELECT 'latest snapshot by MAX(measured_on)', SUM(pm.views), SUM(pm.likes + pm.comments), SUM(pm.clicks)
FROM performance_metrics pm
JOIN deliverables d    ON d.deliverable_id = pm.deliverable_id
JOIN collaborations co ON co.collaboration_id = d.collaboration_id
JOIN campaigns ca      ON ca.campaign_id = co.campaign_id
WHERE ca.brand_id = 87
  AND pm.measured_on = (SELECT MAX(p2.measured_on) FROM performance_metrics p2
                        WHERE p2.deliverable_id = pm.deliverable_id);


-- ── Why pre-aggregate payments and snapshots? (wrong version, for comparison only) ───────
-- Joining payments (or all snapshots) directly repeats a collaboration once per payment (or per
-- day), so COUNT and SUM(agreed_fee) count it several times, and summing every daily cumulative
-- snapshot counts the same views again and again.
--
-- SELECT ca.campaign_id,
--        COUNT(co.collaboration_id) FILTER (WHERE co.status <> 'cancelled') AS collaborations,
--        SUM(co.agreed_fee) FILTER (WHERE co.status <> 'cancelled')        AS committed
-- FROM campaigns ca
-- LEFT JOIN collaborations co ON co.campaign_id = ca.campaign_id
-- LEFT JOIN payments p        ON p.collaboration_id = co.collaboration_id   -- multiplies rows
-- WHERE ca.brand_id = 87
-- GROUP BY ca.campaign_id;
