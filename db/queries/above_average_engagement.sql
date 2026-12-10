-- Q-06 · Alperen Sağlam · FR-14, FR-15
-- Creators of one campaign whose engagement rate is above the campaign average.
-- performance_metrics holds CUMULATIVE daily snapshots, so only the latest snapshot
-- of each deliverable is used (snapshots are never summed).
-- Techniques: CTEs, correlated subquery (latest snapshot), nested subquery (average),
-- JOINs, GROUP BY, NULLIF to avoid division by zero.
-- psycopg named parameters: %(campaign_id)s, %(brand_id)s
WITH latest AS (
    SELECT pm.deliverable_id, pm.views, pm.likes, pm.comments, pm.clicks
    FROM performance_metrics pm
    WHERE pm.measured_on = (SELECT MAX(p2.measured_on)
                            FROM performance_metrics p2
                            WHERE p2.deliverable_id = pm.deliverable_id)
),
per_creator AS (
    SELECT cr.creator_id, cr.display_name, co.agreed_fee,
           SUM(l.views)                  AS views,
           SUM(l.likes + l.comments)     AS interactions,
           SUM(l.clicks)                 AS clicks
    FROM collaborations co
    JOIN campaigns ca    ON ca.campaign_id = co.campaign_id
    JOIN creators cr     ON cr.creator_id = co.creator_id
    JOIN deliverables d  ON d.collaboration_id = co.collaboration_id AND d.status = 'approved'
    JOIN latest l        ON l.deliverable_id = d.deliverable_id
    WHERE co.campaign_id = %(campaign_id)s
      AND ca.brand_id = %(brand_id)s
    GROUP BY cr.creator_id, cr.display_name, co.agreed_fee
)
SELECT display_name, views, interactions, clicks,
       ROUND(interactions::numeric / NULLIF(views, 0), 4) AS engagement_rate,
       ROUND(agreed_fee / NULLIF(clicks, 0), 2)           AS cost_per_click
FROM per_creator
WHERE interactions::numeric / NULLIF(views, 0) >
      (SELECT AVG(interactions::numeric / NULLIF(views, 0)) FROM per_creator)
ORDER BY engagement_rate DESC;
