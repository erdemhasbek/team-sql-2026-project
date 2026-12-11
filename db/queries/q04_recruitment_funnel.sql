-- Q-04 · Recruitment funnel per campaign of one brand (owner: Erdem Hasbek)
-- Requirements: FR-07 (brand reviews applications), FR-08 (brand sends invitations);
--               shown to the brand as the recruitment funnel page (GET /brands/funnel);
--               the parameterized version used by the app is Q04_SQL in routes/matching.py
-- Tables: campaigns, applications, invitations
-- Techniques: CTE (WITH) + UNION ALL that merges the two request tables into one stream,
--             LEFT JOIN (campaigns without any request still appear), aggregate FILTER,
--             NULLIF against division by zero, GROUP BY the primary key, pagination
--
-- One row per campaign of the brand:
--   applications / invitations   number of requests through each channel
--   pending                      requests still waiting for an answer
--   accepted                     requests that became a collaboration (each pair has at most one)
--   rejected / declined          applications rejected by the brand / invitations declined by the creator
--   withdrawn_or_cancelled       requests that ended without a decision (withdrawn by the creator, or
--                                cancelled automatically because the pair's other request was accepted
--                                or the campaign was closed)
--   acceptance_rate_pct          accepted / (accepted + rejected + declined) * 100
--                                Withdrawn and cancelled requests were never decided, so they are left
--                                out; NULL when nothing has been decided yet.
--   avg_proposed_fee / avg_offered_fee   average fee asked by creators / offered by the brand
--
-- Example brand: brand_id 77 = brand72@example.com (Bilgin Ltd., 17 campaigns).
-- In Flask the brand comes from the session: WHERE ca.brand_id = %(brand_id)s,
-- and the page is LIMIT 20 OFFSET %(offset)s (NFR-06).

WITH requests AS (                  -- one row per request, whichever table it is stored in
    SELECT campaign_id, 'application' AS channel, status, proposed_fee AS fee FROM applications
    UNION ALL
    SELECT campaign_id, 'invitation'  AS channel, status, offered_fee  AS fee FROM invitations
)
SELECT ca.campaign_id, ca.title, ca.status AS campaign_status, ca.budget,
       COUNT(r.channel) FILTER (WHERE r.channel = 'application')                AS applications,
       COUNT(r.channel) FILTER (WHERE r.channel = 'invitation')                 AS invitations,
       COUNT(r.channel) FILTER (WHERE r.status = 'pending')                     AS pending,
       COUNT(r.channel) FILTER (WHERE r.status = 'accepted')                    AS accepted,
       COUNT(r.channel) FILTER (WHERE r.status = 'rejected')                    AS rejected,
       COUNT(r.channel) FILTER (WHERE r.status = 'declined')                    AS declined,
       COUNT(r.channel) FILTER (WHERE r.status IN ('withdrawn', 'cancelled'))   AS withdrawn_or_cancelled,
       ROUND(100.0 * COUNT(r.channel) FILTER (WHERE r.status = 'accepted')
             / NULLIF(COUNT(r.channel) FILTER (WHERE r.status IN ('accepted', 'rejected', 'declined')), 0),
             1)                                                                 AS acceptance_rate_pct,
       ROUND(AVG(r.fee) FILTER (WHERE r.channel = 'application'), 2)            AS avg_proposed_fee,
       ROUND(AVG(r.fee) FILTER (WHERE r.channel = 'invitation'), 2)             AS avg_offered_fee
FROM campaigns ca
LEFT JOIN requests r ON r.campaign_id = ca.campaign_id
WHERE ca.brand_id = 77                                   -- Flask: %(brand_id)s
GROUP BY ca.campaign_id                                  -- PK, so title/status/budget may be selected
ORDER BY ca.created_at DESC
LIMIT 20 OFFSET 0;                                       -- Flask: OFFSET %(offset)s
