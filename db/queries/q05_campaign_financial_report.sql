-- Q-05 · Campaign financial report of one brand (owner: Emir Selim İslam)
-- Requirements: FR-15 (campaign report), FR-13 (payments); used by GET /reports/finance
-- Tables: campaigns, collaborations, payments
-- Techniques: CTE (WITH) that pre-aggregates payments, LEFT JOIN, aggregate FILTER, COALESCE,
--             GROUP BY the primary key, arithmetic on aggregates, ORDER BY
--
-- One row per campaign of the brand:
--   collaborations      collaborations that are not cancelled (active + completed)
--   cancelled           cancelled collaborations (added in M3 so that 'paid' can be read correctly)
--   committed           sum of agreed_fee of the non-cancelled collaborations
--   paid                sum of payments with status 'paid' (also money already paid on a deal
--                       that was cancelled later: it really left the brand's account)
--   pending             sum of payments with status 'pending'
--   outstanding         agreed_fee - paid, summed over non-cancelled collaborations (still owed)
--   uncommitted_budget  campaign budget - committed
--
-- Example brand: brand_id 87 = brand82@example.com (Thomas PLC, 14 campaigns).
-- In Flask (routes/collaborations.py) the brand is a parameter: WHERE ca.brand_id = %(brand_id)s

WITH pay AS (                       -- one row per collaboration, so no collaboration is counted twice
    SELECT collaboration_id,
           SUM(amount) FILTER (WHERE status = 'paid')    AS paid,
           SUM(amount) FILTER (WHERE status = 'pending') AS pending
    FROM payments
    GROUP BY collaboration_id
)
SELECT ca.campaign_id, ca.title, ca.status, ca.budget,
       COUNT(co.collaboration_id) FILTER (WHERE co.status <> 'cancelled')          AS collaborations,
       COUNT(co.collaboration_id) FILTER (WHERE co.status = 'cancelled')           AS cancelled,
       COALESCE(SUM(co.agreed_fee) FILTER (WHERE co.status <> 'cancelled'), 0)     AS committed,
       COALESCE(SUM(p.paid), 0)                                                    AS paid,
       COALESCE(SUM(p.pending), 0)                                                 AS pending,
       COALESCE(SUM(co.agreed_fee - COALESCE(p.paid, 0))
                FILTER (WHERE co.status <> 'cancelled'), 0)                        AS outstanding,
       ca.budget - COALESCE(SUM(co.agreed_fee) FILTER (WHERE co.status <> 'cancelled'), 0)
                                                                                   AS uncommitted_budget
FROM campaigns ca
LEFT JOIN collaborations co ON co.campaign_id = ca.campaign_id
LEFT JOIN pay p             ON p.collaboration_id = co.collaboration_id
WHERE ca.brand_id = 87
GROUP BY ca.campaign_id                 -- campaign_id is the PK, so title, status, budget may be selected
ORDER BY outstanding DESC, ca.campaign_id;


-- ── Verification: the report adds up to the base tables (both rows must be equal) ──
WITH pay AS (
    SELECT collaboration_id,
           SUM(amount) FILTER (WHERE status = 'paid')    AS paid,
           SUM(amount) FILTER (WHERE status = 'pending') AS pending
    FROM payments GROUP BY collaboration_id
),
report AS (
    SELECT COUNT(co.collaboration_id) FILTER (WHERE co.status <> 'cancelled')      AS collaborations,
           COALESCE(SUM(co.agreed_fee) FILTER (WHERE co.status <> 'cancelled'), 0) AS committed,
           COALESCE(SUM(p.paid), 0)    AS paid,
           COALESCE(SUM(p.pending), 0) AS pending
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


-- ── Why the CTE? (wrong version, for comparison only) ──────────────────────────────
-- Joining payments directly repeats a collaboration once per payment, so COUNT and
-- SUM(agreed_fee) count it several times. For campaign 650 this reports 7 collaborations and
-- 21,950 committed instead of 4 and 12,950.
--
-- SELECT ca.campaign_id,
--        COUNT(co.collaboration_id) FILTER (WHERE co.status <> 'cancelled') AS collaborations,
--        SUM(co.agreed_fee) FILTER (WHERE co.status <> 'cancelled')        AS committed
-- FROM campaigns ca
-- LEFT JOIN collaborations co ON co.campaign_id = ca.campaign_id
-- LEFT JOIN payments p        ON p.collaboration_id = co.collaboration_id   -- multiplies rows
-- WHERE ca.brand_id = 87
-- GROUP BY ca.campaign_id;
