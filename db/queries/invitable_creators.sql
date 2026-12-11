-- Q-02: campaign ownership and matching niche; exclude existing requests.
SELECT cr.creator_id, cr.display_name, cr.main_platform, cr.follower_count
FROM campaigns c
JOIN creator_niches cn ON cn.niche_id = c.niche_id
JOIN creators cr ON cr.creator_id = cn.creator_id
JOIN users u ON u.user_id = cr.creator_id
JOIN users bu ON bu.user_id = c.brand_id
WHERE c.campaign_id = %(campaign_id)s AND c.brand_id = %(brand_id)s
  AND c.status = 'open' AND c.end_date >= CURRENT_DATE
  AND u.status = 'active' AND bu.status = 'active'
  AND cr.follower_count >= %(min_followers)s
  AND cr.follower_count <= %(max_followers)s
  AND NOT EXISTS (SELECT 1 FROM applications a WHERE a.campaign_id = c.campaign_id AND a.creator_id = cr.creator_id)
  AND NOT EXISTS (SELECT 1 FROM invitations i WHERE i.campaign_id = c.campaign_id AND i.creator_id = cr.creator_id)
  AND NOT EXISTS (SELECT 1 FROM collaborations co WHERE co.campaign_id = c.campaign_id AND co.creator_id = cr.creator_id)
ORDER BY cr.follower_count DESC, cr.creator_id LIMIT 20 OFFSET %(offset)s;
