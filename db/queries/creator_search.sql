-- FR-17: EXISTS avoids duplicate creators with multiple niches.
SELECT c.creator_id, c.display_name, c.bio, c.main_platform, c.follower_count
FROM creators c JOIN users u ON u.user_id = c.creator_id
WHERE u.status = 'active'
  AND (%(platform)s::text IS NULL OR c.main_platform = %(platform)s)
  AND (%(min_followers)s::integer IS NULL OR c.follower_count >= %(min_followers)s)
  AND (%(max_followers)s::integer IS NULL OR c.follower_count <= %(max_followers)s)
  AND (%(niche_id)s::integer IS NULL OR EXISTS (
      SELECT 1 FROM creator_niches cn WHERE cn.creator_id = c.creator_id
      AND cn.niche_id = %(niche_id)s))
ORDER BY c.follower_count DESC, c.creator_id
LIMIT 20 OFFSET %(offset)s;
