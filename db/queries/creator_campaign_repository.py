"""Raw SQL repository. Caller supplies authenticated session IDs and a psycopg 3 connection.
Use with a request-scoped transaction; authorization/CSRF and input validation belong in Flask.
"""
from pathlib import Path

HERE = Path(__file__).resolve().parent

class BudgetBelowCommitments(ValueError):
    def __init__(self, committed):
        self.committed = committed
        super().__init__(
            f"Campaign budget cannot be lower than existing commitments ({committed:.2f})."
        )


def save_creator(conn, creator_id, display_name, bio, main_platform, follower_count, niche_ids):
    with conn.transaction():
        row = conn.execute('''SELECT user_id FROM users WHERE user_id=%s AND role='creator' AND status='active' FOR UPDATE''', (creator_id,)).fetchone()
        if not row:
            raise PermissionError('Active creator required')
        conn.execute('''INSERT INTO creators(creator_id,display_name,bio,main_platform,follower_count)
            VALUES(%s,%s,%s,%s,%s) ON CONFLICT(creator_id) DO UPDATE SET
            display_name=EXCLUDED.display_name,bio=EXCLUDED.bio,main_platform=EXCLUDED.main_platform,
            follower_count=EXCLUDED.follower_count''', (creator_id,display_name,bio,main_platform,follower_count))
        conn.execute('DELETE FROM creator_niches WHERE creator_id=%s',(creator_id,))
        with conn.cursor() as cur:
            cur.executemany('INSERT INTO creator_niches(creator_id,niche_id) VALUES(%s,%s)', [(creator_id,n) for n in sorted(set(niche_ids))])

def public_creator(conn, creator_id):
    return conn.execute('''SELECT c.creator_id,c.display_name,c.bio,c.main_platform,c.follower_count,
        ARRAY(SELECT n.name FROM creator_niches cn JOIN niches n USING(niche_id)
        WHERE cn.creator_id=c.creator_id ORDER BY n.name) AS niches
        FROM creators c JOIN users u ON u.user_id=c.creator_id
        WHERE c.creator_id=%s AND u.status='active' ''',(creator_id,)).fetchone()

def create_campaign(conn, brand_id, niche_id, title, requirements, budget, start_date, end_date):
    return conn.execute('''INSERT INTO campaigns(brand_id,niche_id,title,requirements,budget,start_date,end_date)
        SELECT b.brand_id,%s,%s,%s,%s,%s,%s FROM brands b JOIN users u ON u.user_id=b.brand_id
        WHERE b.brand_id=%s AND u.status='active' RETURNING campaign_id''',
        (niche_id,title,requirements,budget,start_date,end_date,brand_id)).fetchone()

def edit_campaign(conn, brand_id, campaign_id, niche_id, title, requirements, budget, start_date, end_date):
    with conn.transaction():
        campaign = conn.execute('''SELECT c.campaign_id
            FROM campaigns c JOIN users u ON u.user_id=c.brand_id
            WHERE c.campaign_id=%s AND c.brand_id=%s
              AND u.role='brand' AND u.status='active'
            FOR UPDATE OF c''', (campaign_id, brand_id)).fetchone()
        if not campaign:
            return None
        commitments = conn.execute('''SELECT COALESCE(SUM(agreed_fee), 0) AS committed
            FROM collaborations
            WHERE campaign_id=%s AND status <> 'cancelled' ''', (campaign_id,)).fetchone()
        if budget < commitments["committed"]:
            raise BudgetBelowCommitments(commitments["committed"])
        return conn.execute('''UPDATE campaigns SET niche_id=%s,title=%s,requirements=%s,budget=%s,start_date=%s,end_date=%s
            WHERE campaign_id=%s AND brand_id=%s
              AND EXISTS(SELECT 1 FROM users WHERE user_id=%s AND role='brand' AND status='active')
            RETURNING campaign_id''',
            (niche_id,title,requirements,budget,start_date,end_date,campaign_id,brand_id,brand_id)).fetchone()

def set_campaign_status(conn, brand_id, campaign_id, status):
    if status not in ('open','closed'):
        raise ValueError('Invalid status')
    with conn.transaction():
        campaign=conn.execute('''SELECT c.campaign_id
            FROM campaigns c JOIN users u ON u.user_id=c.brand_id
            WHERE c.campaign_id=%s AND c.brand_id=%s
              AND u.role='brand' AND u.status='active'
            FOR UPDATE OF c''',(campaign_id,brand_id)).fetchone()
        if not campaign:
            return None
        row=conn.execute('''UPDATE campaigns SET status=%s
            WHERE campaign_id=%s AND brand_id=%s AND status<>%s
            RETURNING campaign_id''',(status,campaign_id,brand_id,status)).fetchone()
        if row and status=='closed':
            conn.execute("UPDATE applications SET status='cancelled',resolved_at=now() WHERE campaign_id=%s AND status='pending'",(campaign_id,))
            conn.execute("UPDATE invitations SET status='cancelled',resolved_at=now() WHERE campaign_id=%s AND status='pending'",(campaign_id,))
        return row

def delete_campaign(conn, brand_id, campaign_id):
    with conn.transaction():
        campaign=conn.execute('''SELECT c.campaign_id
            FROM campaigns c JOIN users u ON u.user_id=c.brand_id
            WHERE c.campaign_id=%s AND c.brand_id=%s
              AND u.role='brand' AND u.status='active'
            FOR UPDATE OF c''',(campaign_id,brand_id)).fetchone()
        if not campaign:
            return None
        return conn.execute('''DELETE FROM campaigns
            WHERE campaign_id=%s AND brand_id=%s RETURNING campaign_id''',
            (campaign_id,brand_id)).fetchone()

def search_campaigns(conn, *, niche_id=None,min_budget=None,max_budget=None,start_from=None,end_to=None,keyword=None,offset=0):
    params=locals().copy(); params.pop('conn')
    if offset < 0: raise ValueError('Invalid offset')
    return conn.execute((HERE/'campaign_search.sql').read_text(),params).fetchall()

def search_creators(conn, *, niche_id=None,platform=None,min_followers=None,max_followers=None,offset=0):
    params=locals().copy(); params.pop('conn')
    if offset < 0: raise ValueError('Invalid offset')
    return conn.execute((HERE/'creator_search.sql').read_text(),params).fetchall()

def invitable_creators(conn, brand_id,campaign_id, *, min_followers=0,max_followers=2147483647,offset=0):
    params=locals().copy(); params.pop('conn')
    if offset < 0: raise ValueError('Invalid offset')
    return conn.execute((HERE/'invitable_creators.sql').read_text(),params).fetchall()
