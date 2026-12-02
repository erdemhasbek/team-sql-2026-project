-- Q-07 · Alperen Sağlam · FR-11, FR-12
-- Overdue deliverables of one brand with the number of revision rounds.
-- Work awaiting the brand's review (submitted) is not overdue: only deliverables
-- still waiting for the creator (pending or revision_requested) are listed.
-- Techniques: JOINs, LEFT JOIN + COUNT, GROUP BY, date arithmetic.
-- psycopg named parameter: %(brand_id)s
SELECT d.deliverable_id, d.title, cr.display_name, ca.title AS campaign,
       d.status, d.due_date,
       CURRENT_DATE - d.due_date        AS days_overdue,
       COUNT(r.revision_request_id)     AS revision_rounds
FROM deliverables d
JOIN collaborations co ON co.collaboration_id = d.collaboration_id AND co.status = 'active'
JOIN campaigns ca      ON ca.campaign_id = co.campaign_id
JOIN creators cr       ON cr.creator_id = co.creator_id
LEFT JOIN revision_requests r ON r.deliverable_id = d.deliverable_id
WHERE ca.brand_id = %(brand_id)s
  AND d.status IN ('pending', 'revision_requested')
  AND d.due_date < CURRENT_DATE
GROUP BY d.deliverable_id, cr.display_name, ca.title
ORDER BY days_overdue DESC, revision_rounds DESC;
