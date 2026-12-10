"""Raw SQL repository for deliverables, revision_requests and performance_metrics.

Owner: Alperen Sağlam (FR-11, FR-12, FR-14, NFR-06, NFR-07).

Every function takes an open psycopg 3 connection and the id of the authenticated
user (brand_id or creator_id from the session). Ownership is checked inside the SQL
itself, so a function returns None (or 0 rows) when the user does not own the row
or the state transition is not allowed. Values are always passed as bound
parameters (NFR-03); no SQL is built from user input.

State machine of a deliverable (Milestone 2, Section 6):
    pending -> submitted -> approved | revision_requested
    revision_requested -> submitted
    'approved' is final. Only a 'pending' deliverable can be deleted.
Transitions are guarded updates: the expected old state is part of the WHERE clause,
so an invalid transition updates 0 rows instead of corrupting the data.
"""
from pathlib import Path

HERE = Path(__file__).resolve().parent
PAGE_SIZE = 20   # NFR-06: listing screens show at most 20 items per page

# A brand may act on a deliverable only if it owns the campaign, its account is
# active and the collaboration is still active.
_BRAND_OWNS = """
    collaboration_id IN (
        SELECT co.collaboration_id
        FROM collaborations co
        JOIN campaigns ca ON ca.campaign_id = co.campaign_id
        JOIN users u      ON u.user_id = ca.brand_id AND u.status = 'active'
        WHERE ca.brand_id = %(brand_id)s AND co.status = 'active')
"""

# Same rule for the creator side of the collaboration.
_CREATOR_OWNS = """
    collaboration_id IN (
        SELECT co.collaboration_id
        FROM collaborations co
        JOIN users u ON u.user_id = co.creator_id AND u.status = 'active'
        WHERE co.creator_id = %(creator_id)s AND co.status = 'active')
"""


# ── deliverables (FR-11) ─────────────────────────────────────────────────────

def create_deliverable(conn, brand_id, collaboration_id, title, description, due_date):
    """C: the brand defines a new deliverable (status 'pending')."""
    return conn.execute(
        f"""INSERT INTO deliverables (collaboration_id, title, description, due_date)
            SELECT collaboration_id, %(title)s, %(description)s, %(due_date)s
            FROM collaborations
            WHERE collaboration_id = %(collaboration_id)s AND {_BRAND_OWNS}
            RETURNING deliverable_id""",
        dict(brand_id=brand_id, collaboration_id=collaboration_id, title=title,
             description=description, due_date=due_date)).fetchone()


def list_deliverables(conn, user_id, collaboration_id, offset=0):
    """R: deliverables of one collaboration, visible to its brand and its creator."""
    if offset < 0:
        raise ValueError("Invalid offset")
    return conn.execute(
        """SELECT d.deliverable_id, d.title, d.description, d.due_date, d.content_url,
                  d.status, d.submitted_at, d.approved_at,
                  (SELECT COUNT(*) FROM revision_requests r
                   WHERE r.deliverable_id = d.deliverable_id) AS revision_rounds
           FROM deliverables d
           JOIN collaborations co ON co.collaboration_id = d.collaboration_id
           JOIN campaigns ca      ON ca.campaign_id = co.campaign_id
           WHERE d.collaboration_id = %(collaboration_id)s
             AND %(user_id)s IN (ca.brand_id, co.creator_id)
           ORDER BY d.due_date, d.deliverable_id
           LIMIT %(limit)s OFFSET %(offset)s""",
        dict(user_id=user_id, collaboration_id=collaboration_id,
             limit=PAGE_SIZE, offset=offset)).fetchall()


def update_deliverable(conn, brand_id, deliverable_id, title, description, due_date):
    """U: the brand edits a deliverable's definition while it is still 'pending'."""
    return conn.execute(
        f"""UPDATE deliverables
            SET title = %(title)s, description = %(description)s, due_date = %(due_date)s
            WHERE deliverable_id = %(deliverable_id)s AND status = 'pending' AND {_BRAND_OWNS}
            RETURNING deliverable_id""",
        dict(brand_id=brand_id, deliverable_id=deliverable_id, title=title,
             description=description, due_date=due_date)).fetchone()


def delete_deliverable(conn, brand_id, deliverable_id):
    """D: allowed only before the first submission (FR-11)."""
    return conn.execute(
        f"""DELETE FROM deliverables
            WHERE deliverable_id = %(deliverable_id)s AND status = 'pending' AND {_BRAND_OWNS}
            RETURNING deliverable_id""",
        dict(brand_id=brand_id, deliverable_id=deliverable_id)).fetchone()


def submit_deliverable(conn, creator_id, deliverable_id, content_url):
    """U: the creator submits or resubmits content (pending | revision_requested -> submitted)."""
    return conn.execute(
        f"""UPDATE deliverables
            SET status = 'submitted', content_url = %(content_url)s, submitted_at = now()
            WHERE deliverable_id = %(deliverable_id)s
              AND status IN ('pending', 'revision_requested') AND {_CREATOR_OWNS}
            RETURNING deliverable_id, status""",
        dict(creator_id=creator_id, deliverable_id=deliverable_id,
             content_url=content_url)).fetchone()


# ── review: approve / request revision (FR-12) ───────────────────────────────

def approve_deliverable(conn, brand_id, deliverable_id):
    """U: submitted -> approved. 'approved' is final."""
    return conn.execute(
        f"""UPDATE deliverables
            SET status = 'approved', approved_at = now()
            WHERE deliverable_id = %(deliverable_id)s AND status = 'submitted' AND {_BRAND_OWNS}
            RETURNING deliverable_id, status""",
        dict(brand_id=brand_id, deliverable_id=deliverable_id)).fetchone()


def request_revision(conn, brand_id, deliverable_id, feedback):
    """U + C in one transaction: submitted -> revision_requested, and one revision_requests row.

    If the guarded UPDATE matches no row, nothing is inserted.
    """
    with conn.transaction():
        row = conn.execute(
            f"""UPDATE deliverables SET status = 'revision_requested'
                WHERE deliverable_id = %(deliverable_id)s AND status = 'submitted' AND {_BRAND_OWNS}
                RETURNING deliverable_id""",
            dict(brand_id=brand_id, deliverable_id=deliverable_id)).fetchone()
        if row is None:
            return None
        return conn.execute(
            """INSERT INTO revision_requests (deliverable_id, feedback)
               VALUES (%s, %s) RETURNING revision_request_id""",
            (deliverable_id, feedback)).fetchone()


def list_revisions(conn, user_id, deliverable_id):
    """R: revision history of one deliverable, newest first, for its brand or creator."""
    return conn.execute(
        """SELECT r.revision_request_id, r.feedback, r.requested_at
           FROM revision_requests r
           JOIN deliverables d    ON d.deliverable_id = r.deliverable_id
           JOIN collaborations co ON co.collaboration_id = d.collaboration_id
           JOIN campaigns ca      ON ca.campaign_id = co.campaign_id
           WHERE r.deliverable_id = %(deliverable_id)s
             AND %(user_id)s IN (ca.brand_id, co.creator_id)
           ORDER BY r.requested_at DESC""",
        dict(user_id=user_id, deliverable_id=deliverable_id)).fetchall()


# ── performance_metrics (FR-14) ──────────────────────────────────────────────
# Rows are cumulative daily snapshots. Accepted only for the creator's own approved
# deliverables, with measured_on between the approval date and today.

_CREATOR_APPROVED = """
    SELECT d.deliverable_id
    FROM deliverables d
    JOIN collaborations co ON co.collaboration_id = d.collaboration_id
    JOIN users u           ON u.user_id = co.creator_id AND u.status = 'active'
    WHERE co.creator_id = %(creator_id)s AND d.status = 'approved'
      AND %(measured_on)s::date BETWEEN d.approved_at::date AND CURRENT_DATE
"""


def add_metric(conn, creator_id, deliverable_id, measured_on, views, likes, comments, clicks):
    """C: one snapshot per deliverable per day (UNIQUE raises on a duplicate day)."""
    return conn.execute(
        f"""INSERT INTO performance_metrics
                (deliverable_id, measured_on, views, likes, comments, clicks)
            SELECT deliverable_id, %(measured_on)s, %(views)s, %(likes)s, %(comments)s, %(clicks)s
            FROM ({_CREATOR_APPROVED} AND d.deliverable_id = %(deliverable_id)s) ok
            RETURNING performance_metric_id""",
        dict(creator_id=creator_id, deliverable_id=deliverable_id, measured_on=measured_on,
             views=views, likes=likes, comments=comments, clicks=clicks)).fetchone()


def list_metrics(conn, user_id, deliverable_id):
    """R: snapshots of one deliverable, for its brand or creator."""
    return conn.execute(
        """SELECT pm.performance_metric_id, pm.measured_on, pm.views, pm.likes,
                  pm.comments, pm.clicks, pm.recorded_at
           FROM performance_metrics pm
           JOIN deliverables d    ON d.deliverable_id = pm.deliverable_id
           JOIN collaborations co ON co.collaboration_id = d.collaboration_id
           JOIN campaigns ca      ON ca.campaign_id = co.campaign_id
           WHERE pm.deliverable_id = %(deliverable_id)s
             AND %(user_id)s IN (ca.brand_id, co.creator_id)
           ORDER BY pm.measured_on""",
        dict(user_id=user_id, deliverable_id=deliverable_id)).fetchall()


def update_metric(conn, creator_id, metric_id, views, likes, comments, clicks):
    """U: the creator corrects the numbers of an existing snapshot."""
    return conn.execute(
        """UPDATE performance_metrics pm
           SET views = %(views)s, likes = %(likes)s, comments = %(comments)s,
               clicks = %(clicks)s, recorded_at = now()
           FROM deliverables d, collaborations co
           WHERE pm.performance_metric_id = %(metric_id)s
             AND d.deliverable_id = pm.deliverable_id
             AND co.collaboration_id = d.collaboration_id
             AND co.creator_id = %(creator_id)s
           RETURNING pm.performance_metric_id""",
        dict(creator_id=creator_id, metric_id=metric_id, views=views, likes=likes,
             comments=comments, clicks=clicks)).fetchone()


def delete_metric(conn, creator_id, metric_id):
    """D: the creator deletes one of their own snapshots."""
    return conn.execute(
        """DELETE FROM performance_metrics pm
           USING deliverables d, collaborations co
           WHERE pm.performance_metric_id = %(metric_id)s
             AND d.deliverable_id = pm.deliverable_id
             AND co.collaboration_id = d.collaboration_id
             AND co.creator_id = %(creator_id)s
           RETURNING pm.performance_metric_id""",
        dict(creator_id=creator_id, metric_id=metric_id)).fetchone()


# ── complex queries planned in Milestone 2 ───────────────────────────────────

def overdue_deliverables(conn, brand_id):
    """Q-07 (FR-11, FR-12): a brand's overdue deliverables with revision rounds."""
    return conn.execute((HERE / "overdue_deliverables.sql").read_text(),
                        dict(brand_id=brand_id)).fetchall()


def above_average_engagement(conn, brand_id, campaign_id):
    """Q-06 (FR-14, FR-15): creators above the campaign's average engagement rate."""
    return conn.execute((HERE / "above_average_engagement.sql").read_text(),
                        dict(brand_id=brand_id, campaign_id=campaign_id)).fetchall()
