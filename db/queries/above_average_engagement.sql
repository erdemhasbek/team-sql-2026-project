-- Q-06 · Alperen Sağlam · FR-14, FR-15
-- Creators of one campaign whose engagement rate is above the campaign's engagement rate.
--
-- performance_metrics holds CUMULATIVE daily snapshots, so only the latest snapshot of each
-- approved deliverable is used (snapshots are never summed over days).
-- Engagement rate = (likes + comments) / views, in percent. The campaign's rate is computed the same
-- way over all its measured creators (total interactions / total views). This is also how the
-- campaign report Q-05 computes engagement, so both reports show the same campaign rate. (Milestone 2
-- compared with the plain average of the creators' rates; that average lets a creator with 300 views
-- weigh as much as one with 300,000, so the campaign total is used as the benchmark instead.)
--
-- The campaign (and its brand) is filtered first, so only that campaign's snapshots are read; the
-- latest-snapshot subquery uses the index of UNIQUE (deliverable_id, measured_on).
-- Returns no rows for a campaign of another brand (NFR-02 is also checked by the route).
--
-- Techniques: CTEs, correlated subquery (latest snapshot per deliverable), nested subquery in WHERE
-- (campaign rate), JOINs, GROUP BY with SUM, NULLIF against division by zero, window function
-- COUNT(*) OVER () for the number of rows on all pages, LIMIT/OFFSET (20 per page, NFR-06).
-- psycopg named parameters: %(campaign_id)s, %(brand_id)s, %(limit)s, %(offset)s
WITH latest AS (
    SELECT co.collaboration_id, co.creator_id, co.agreed_fee,
           pm.views, pm.likes, pm.comments, pm.clicks
    FROM campaigns ca
    JOIN collaborations co      ON co.campaign_id = ca.campaign_id
    JOIN deliverables d         ON d.collaboration_id = co.collaboration_id AND d.status = 'approved'
    JOIN performance_metrics pm ON pm.deliverable_id = d.deliverable_id
    WHERE ca.campaign_id = %(campaign_id)s
      AND ca.brand_id = %(brand_id)s
      AND pm.measured_on = (SELECT MAX(p2.measured_on)
                            FROM performance_metrics p2
                            WHERE p2.deliverable_id = d.deliverable_id)
),
per_creator AS (
    SELECT collaboration_id, creator_id, agreed_fee,
           SUM(views)                    AS views,
           SUM(likes::bigint + comments) AS interactions,
           SUM(clicks)                   AS clicks,
           COUNT(*)                      AS deliverables
    FROM latest
    GROUP BY collaboration_id, creator_id, agreed_fee
)
SELECT pc.collaboration_id, cr.creator_id, cr.display_name, cr.main_platform, pc.deliverables,
       pc.views, pc.interactions, pc.clicks, pc.agreed_fee,
       ROUND(100.0 * pc.interactions / NULLIF(pc.views, 0), 2) AS engagement_rate,
       ROUND(pc.agreed_fee / NULLIF(pc.clicks, 0), 2)          AS cost_per_click,
       COUNT(*) OVER ()                                         AS total_rows
FROM per_creator pc
JOIN creators cr ON cr.creator_id = pc.creator_id
WHERE pc.interactions::numeric / NULLIF(pc.views, 0) >
      (SELECT SUM(interactions)::numeric / NULLIF(SUM(views), 0) FROM per_creator)
ORDER BY engagement_rate DESC, cr.display_name, cr.creator_id
LIMIT %(limit)s OFFSET %(offset)s;
