-- Q-01: Platform overview by brand industry (FR-16 / Admin platform report)
-- Pre-aggregates paid payments per collaboration in a derived table so that
-- multiple instalments do not duplicate collaboration rows or inflate committed_fees.
SELECT
    b.industry,
    COUNT(DISTINCT b.brand_id) AS brand_count,
    COUNT(DISTINCT c.campaign_id) FILTER (WHERE c.status = 'open') AS open_campaigns,
    COUNT(DISTINCT co.collaboration_id) FILTER (WHERE co.status <> 'cancelled') AS collaborations,
    COALESCE(SUM(co.agreed_fee) FILTER (WHERE co.status <> 'cancelled'), 0)::NUMERIC(12, 2) AS committed_fees,
    COALESCE(SUM(p.paid_amount) FILTER (WHERE co.status <> 'cancelled'), 0)::NUMERIC(12, 2) AS paid_total
FROM brands b
LEFT JOIN campaigns c ON c.brand_id = b.brand_id
LEFT JOIN collaborations co ON co.campaign_id = c.campaign_id
LEFT JOIN (
    SELECT
        collaboration_id,
        COALESCE(SUM(amount) FILTER (WHERE status = 'paid'), 0) AS paid_amount
    FROM payments
    GROUP BY collaboration_id
) p ON p.collaboration_id = co.collaboration_id
GROUP BY b.industry
HAVING COUNT(DISTINCT c.campaign_id) > 0
ORDER BY committed_fees DESC, brand_count DESC, b.industry ASC;