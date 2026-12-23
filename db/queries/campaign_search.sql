-- FR-05 / Q-03 / NFR-04: psycopg named parameters.
SELECT c.campaign_id, c.brand_id, c.title, c.requirements, c.budget, c.start_date,
       c.end_date, b.company_name, n.name AS niche,
       COUNT(a.application_id) AS application_count
FROM campaigns c
JOIN brands b ON b.brand_id = c.brand_id
JOIN users u ON u.user_id = b.brand_id
JOIN niches n ON n.niche_id = c.niche_id
LEFT JOIN applications a ON a.campaign_id = c.campaign_id
WHERE c.status = 'open' AND u.status = 'active'
  AND c.end_date >= CURRENT_DATE
  AND (%(niche_id)s::integer IS NULL OR c.niche_id = %(niche_id)s)
  AND (%(min_budget)s::numeric IS NULL OR c.budget >= %(min_budget)s)
  AND (%(max_budget)s::numeric IS NULL OR c.budget <= %(max_budget)s)
  AND (%(start_from)s::date IS NULL OR c.start_date >= %(start_from)s)
  AND (%(end_to)s::date IS NULL OR c.end_date <= %(end_to)s)
  AND (%(keyword)s::text IS NULL OR
       c.title ILIKE '%%' || %(keyword)s || '%%'
       OR c.requirements ILIKE '%%' || %(keyword)s || '%%')
GROUP BY c.campaign_id, b.company_name, n.name
ORDER BY c.start_date, c.campaign_id
LIMIT 20 OFFSET %(offset)s;
