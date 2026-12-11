"""Raw SQL repository for deliverables, revision_requests and performance_metrics.

Owner: Alperen Sağlam (FR-11, FR-12, FR-14, NFR-06, NFR-07) · complex queries Q-06, Q-07.

Every function takes an open psycopg 3 connection whose rows are dictionaries (the Flask app passes
db.get_db(), the smoke test its own connection). Every SQL statement is a constant string below and
every value is a bound %(name)s parameter (NFR-03); no SQL text is built at run time. The two complex
queries live in their own .sql files, which are read once when this module is imported.

Ownership and state rules are part of the write statements themselves (guarded updates): the
expected old state and the owner are in the WHERE clause, so a forbidden action or an invalid
transition changes 0 rows and the function returns None. Two simultaneous requests can therefore
never both succeed (e.g. "approve" and "request revision" on the same submission).

State machine of a deliverable (Milestone 2, Section 6):
    pending -> submitted -> approved | revision_requested
    revision_requested -> submitted
    'approved' is final. Only a 'pending' (never submitted) deliverable can be deleted.
Deliverables can be defined, changed, submitted and reviewed only while the collaboration is active.

performance_metrics rows are CUMULATIVE daily snapshots (Milestone 2, Table 13):
  * only for the creator's own approved deliverables, measured_on between the approval day and today;
  * one snapshot per deliverable per day (UNIQUE);
  * running totals never go down: every value must be >= the previous snapshot and <= the next one;
  * a snapshot can be corrected or deleted while the collaboration is active; once the brand has
    completed the collaboration the recorded numbers are final, new (later) snapshots can still be added.
Writing a snapshot locks the deliverable row (SELECT ... FOR NO KEY UPDATE), so two concurrent
requests for the same deliverable are checked one after the other and cannot break the ordering.
"""
from __future__ import annotations

from pathlib import Path

from psycopg import errors

HERE = Path(__file__).resolve().parent
PAGE_SIZE = 20                      # NFR-06: listing screens show at most 20 items per page
METRIC_FIELDS = ("views", "likes", "comments", "clicks")

Q06_SQL = (HERE / "above_average_engagement.sql").read_text(encoding="utf-8")
Q07_SQL = (HERE / "overdue_deliverables.sql").read_text(encoding="utf-8")


class MetricRejected(Exception):
    """A metric snapshot breaks a rule; `field` names the form field the message belongs to (NFR-06)."""

    def __init__(self, field, message):
        super().__init__(message)
        self.field = field
        self.message = message


# ── look-ups used by the routes for 404 / 403 decisions ─────────────────────────────────────────

TODAY_SQL = "SELECT CURRENT_DATE AS today"

COLLABORATION_SQL = """
    SELECT co.collaboration_id, co.status, co.campaign_id, co.creator_id, co.agreed_fee,
           ca.title AS campaign, ca.brand_id, ca.end_date AS campaign_end,
           b.company_name AS brand, cr.display_name AS creator
    FROM collaborations co
    JOIN campaigns ca ON ca.campaign_id = co.campaign_id
    JOIN brands b     ON b.brand_id = ca.brand_id
    JOIN creators cr  ON cr.creator_id = co.creator_id
    WHERE co.collaboration_id = %(collaboration_id)s"""

DELIVERABLE_SQL = """
    SELECT d.deliverable_id, d.collaboration_id, d.title, d.description, d.due_date, d.content_url,
           d.status, d.submitted_at, d.approved_at,
           (d.status IN ('pending', 'revision_requested') AND d.due_date < CURRENT_DATE) AS overdue,
           co.status AS collaboration_status, co.creator_id, ca.brand_id, ca.campaign_id,
           ca.title AS campaign, b.company_name AS brand, cr.display_name AS creator
    FROM deliverables d
    JOIN collaborations co ON co.collaboration_id = d.collaboration_id
    JOIN campaigns ca      ON ca.campaign_id = co.campaign_id
    JOIN brands b          ON b.brand_id = ca.brand_id
    JOIN creators cr       ON cr.creator_id = co.creator_id
    WHERE d.deliverable_id = %(deliverable_id)s"""

METRIC_SQL = """
    SELECT pm.performance_metric_id, pm.deliverable_id, pm.measured_on, pm.views, pm.likes,
           pm.comments, pm.clicks, pm.recorded_at,
           d.title, co.creator_id, co.status AS collaboration_status, ca.brand_id
    FROM performance_metrics pm
    JOIN deliverables d    ON d.deliverable_id = pm.deliverable_id
    JOIN collaborations co ON co.collaboration_id = d.collaboration_id
    JOIN campaigns ca      ON ca.campaign_id = co.campaign_id
    WHERE pm.performance_metric_id = %(metric_id)s"""


def today(conn):
    """Today's date in the database session's time zone (the app uses Europe/Istanbul)."""
    return conn.execute(TODAY_SQL).fetchone()["today"]


def get_collaboration(conn, collaboration_id):
    return conn.execute(COLLABORATION_SQL, {"collaboration_id": collaboration_id}).fetchone()


def get_deliverable(conn, deliverable_id):
    return conn.execute(DELIVERABLE_SQL, {"deliverable_id": deliverable_id}).fetchone()


def get_metric(conn, metric_id):
    return conn.execute(METRIC_SQL, {"metric_id": metric_id}).fetchone()


# ── deliverables (FR-11) ────────────────────────────────────────────────────────────────────────

# C: the owning brand defines a deliverable (status 'pending') on an active collaboration.
# The due date may not lie in the past.
CREATE_DELIVERABLE_SQL = """
    INSERT INTO deliverables (collaboration_id, title, description, due_date)
    SELECT co.collaboration_id, %(title)s, %(description)s, %(due_date)s
    FROM collaborations co
    JOIN campaigns ca ON ca.campaign_id = co.campaign_id
    JOIN users u      ON u.user_id = ca.brand_id AND u.status = 'active'
    WHERE co.collaboration_id = %(collaboration_id)s
      AND ca.brand_id = %(brand_id)s
      AND co.status = 'active'
      AND %(due_date)s::date >= CURRENT_DATE
    RETURNING deliverable_id"""

# R: one page of the deliverables of one collaboration (the route checks who may see it).
COLLABORATION_DELIVERABLES_SQL = """
    SELECT d.deliverable_id, d.title, d.due_date, d.status, d.content_url, d.submitted_at, d.approved_at,
           (SELECT COUNT(*) FROM revision_requests r WHERE r.deliverable_id = d.deliverable_id) AS revision_rounds,
           (SELECT COUNT(*) FROM performance_metrics pm WHERE pm.deliverable_id = d.deliverable_id) AS snapshots,
           (d.status IN ('pending', 'revision_requested') AND d.due_date < CURRENT_DATE) AS overdue,
           COUNT(*) OVER () AS total_rows
    FROM deliverables d
    WHERE d.collaboration_id = %(collaboration_id)s
    ORDER BY d.due_date, d.deliverable_id
    LIMIT %(limit)s OFFSET %(offset)s"""

# R: one page of all deliverables the user may see: a brand those of its campaigns, a creator its own,
# an admin all of them. Optional status filter.
DELIVERABLES_SQL = """
    SELECT d.deliverable_id, d.title, d.due_date, d.status, d.submitted_at, d.approved_at,
           co.collaboration_id, co.status AS collaboration_status, ca.title AS campaign,
           b.company_name AS brand, cr.display_name AS creator,
           (d.status IN ('pending', 'revision_requested') AND d.due_date < CURRENT_DATE) AS overdue,
           COUNT(*) OVER () AS total_rows
    FROM deliverables d
    JOIN collaborations co ON co.collaboration_id = d.collaboration_id
    JOIN campaigns ca      ON ca.campaign_id = co.campaign_id
    JOIN brands b          ON b.brand_id = ca.brand_id
    JOIN creators cr       ON cr.creator_id = co.creator_id
    WHERE (%(role)s = 'admin'
           OR (%(role)s = 'brand'   AND ca.brand_id = %(user_id)s)
           OR (%(role)s = 'creator' AND co.creator_id = %(user_id)s))
      AND (%(status)s::text IS NULL OR d.status = %(status)s)
    ORDER BY d.due_date, d.deliverable_id
    LIMIT %(limit)s OFFSET %(offset)s"""

# U: the brand edits a deliverable while it is 'pending'. The new due date may not be in the past,
# unless it is the unchanged old one (so a title can be fixed on an overdue deliverable).
UPDATE_DELIVERABLE_SQL = """
    UPDATE deliverables d
    SET title = %(title)s, description = %(description)s, due_date = %(due_date)s
    FROM collaborations co
    JOIN campaigns ca ON ca.campaign_id = co.campaign_id
    JOIN users u      ON u.user_id = ca.brand_id AND u.status = 'active'
    WHERE d.deliverable_id = %(deliverable_id)s
      AND co.collaboration_id = d.collaboration_id
      AND ca.brand_id = %(brand_id)s
      AND co.status = 'active'
      AND d.status = 'pending'
      AND (%(due_date)s::date >= CURRENT_DATE OR %(due_date)s::date = d.due_date)
    RETURNING d.deliverable_id"""

# D: only before the first submission (FR-11); revision rows would cascade, but a pending
# deliverable has none (a revision needs a submission, and a submitted one never returns to pending).
DELETE_DELIVERABLE_SQL = """
    DELETE FROM deliverables d
    USING collaborations co
    JOIN campaigns ca ON ca.campaign_id = co.campaign_id
    JOIN users u      ON u.user_id = ca.brand_id AND u.status = 'active'
    WHERE d.deliverable_id = %(deliverable_id)s
      AND co.collaboration_id = d.collaboration_id
      AND ca.brand_id = %(brand_id)s
      AND co.status = 'active'
      AND d.status = 'pending'
    RETURNING d.deliverable_id"""

# U: the creator submits or resubmits content: pending | revision_requested -> submitted.
SUBMIT_DELIVERABLE_SQL = """
    UPDATE deliverables d
    SET status = 'submitted', content_url = %(content_url)s, submitted_at = now()
    FROM collaborations co
    JOIN users u ON u.user_id = co.creator_id AND u.status = 'active'
    WHERE d.deliverable_id = %(deliverable_id)s
      AND co.collaboration_id = d.collaboration_id
      AND co.creator_id = %(creator_id)s
      AND co.status = 'active'
      AND d.status IN ('pending', 'revision_requested')
    RETURNING d.deliverable_id, d.status"""


def create_deliverable(conn, brand_id, collaboration_id, title, description, due_date):
    """C (FR-11). Returns {"deliverable_id"} or None if the brand may not add one here."""
    return conn.execute(CREATE_DELIVERABLE_SQL, {
        "brand_id": brand_id, "collaboration_id": collaboration_id, "title": title,
        "description": description, "due_date": due_date}).fetchone()


def list_collaboration_deliverables(conn, collaboration_id, page=1):
    return conn.execute(COLLABORATION_DELIVERABLES_SQL, {
        "collaboration_id": collaboration_id, "limit": PAGE_SIZE,
        "offset": (page - 1) * PAGE_SIZE}).fetchall()


def list_deliverables(conn, role, user_id, status=None, page=1):
    return conn.execute(DELIVERABLES_SQL, {
        "role": role, "user_id": user_id, "status": status, "limit": PAGE_SIZE,
        "offset": (page - 1) * PAGE_SIZE}).fetchall()


def update_deliverable(conn, brand_id, deliverable_id, title, description, due_date):
    """U (FR-11) while pending. Returns {"deliverable_id"} or None."""
    return conn.execute(UPDATE_DELIVERABLE_SQL, {
        "brand_id": brand_id, "deliverable_id": deliverable_id, "title": title,
        "description": description, "due_date": due_date}).fetchone()


def delete_deliverable(conn, brand_id, deliverable_id):
    """D (FR-11) while pending. Returns {"deliverable_id"} or None."""
    return conn.execute(DELETE_DELIVERABLE_SQL, {
        "brand_id": brand_id, "deliverable_id": deliverable_id}).fetchone()


def submit_deliverable(conn, creator_id, deliverable_id, content_url):
    """U (FR-11): submit or resubmit. Returns {"deliverable_id", "status"} or None."""
    return conn.execute(SUBMIT_DELIVERABLE_SQL, {
        "creator_id": creator_id, "deliverable_id": deliverable_id,
        "content_url": content_url}).fetchone()


# ── review: approve / request revision (FR-12) ──────────────────────────────────────────────────

APPROVE_DELIVERABLE_SQL = """
    UPDATE deliverables d
    SET status = 'approved', approved_at = now()
    FROM collaborations co
    JOIN campaigns ca ON ca.campaign_id = co.campaign_id
    JOIN users u      ON u.user_id = ca.brand_id AND u.status = 'active'
    WHERE d.deliverable_id = %(deliverable_id)s
      AND co.collaboration_id = d.collaboration_id
      AND ca.brand_id = %(brand_id)s
      AND co.status = 'active'
      AND d.status = 'submitted'
    RETURNING d.deliverable_id, d.status"""

RETURN_FOR_REVISION_SQL = """
    UPDATE deliverables d
    SET status = 'revision_requested'
    FROM collaborations co
    JOIN campaigns ca ON ca.campaign_id = co.campaign_id
    JOIN users u      ON u.user_id = ca.brand_id AND u.status = 'active'
    WHERE d.deliverable_id = %(deliverable_id)s
      AND co.collaboration_id = d.collaboration_id
      AND ca.brand_id = %(brand_id)s
      AND co.status = 'active'
      AND d.status = 'submitted'
    RETURNING d.deliverable_id"""

INSERT_REVISION_SQL = """
    INSERT INTO revision_requests (deliverable_id, feedback)
    VALUES (%(deliverable_id)s, %(feedback)s)
    RETURNING revision_request_id"""

# Newest first, 20 per page (NFR-06). round is numbered over ALL rounds (1 = the first request) and
# total_rows counts all of them: both window functions run before LIMIT / OFFSET.
REVISIONS_SQL = """
    SELECT r.revision_request_id, r.feedback, r.requested_at,
           ROW_NUMBER() OVER (ORDER BY r.requested_at, r.revision_request_id) AS round,
           COUNT(*) OVER () AS total_rows
    FROM revision_requests r
    WHERE r.deliverable_id = %(deliverable_id)s
    ORDER BY r.requested_at DESC, r.revision_request_id DESC
    LIMIT %(limit)s OFFSET %(offset)s"""


def approve_deliverable(conn, brand_id, deliverable_id):
    """U (FR-12): submitted -> approved. 'approved' is final. Returns a row or None."""
    return conn.execute(APPROVE_DELIVERABLE_SQL, {
        "brand_id": brand_id, "deliverable_id": deliverable_id}).fetchone()


def request_revision(conn, brand_id, deliverable_id, feedback):
    """U + C in one transaction (FR-12): submitted -> revision_requested and one revision_requests row.

    If the guarded UPDATE matches no row (not the owner, not submitted any more), nothing is inserted.
    """
    with conn.transaction():
        row = conn.execute(RETURN_FOR_REVISION_SQL, {
            "brand_id": brand_id, "deliverable_id": deliverable_id}).fetchone()
        if row is None:
            return None
        return conn.execute(INSERT_REVISION_SQL, {
            "deliverable_id": deliverable_id, "feedback": feedback}).fetchone()


def list_revisions(conn, deliverable_id, page=1):
    """R: one page of the revision history of one deliverable, newest first (round 1 = the first
    request). Page 1 starts with the latest request, the one the creator has to work on."""
    return conn.execute(REVISIONS_SQL, {"deliverable_id": deliverable_id, "limit": PAGE_SIZE,
                                        "offset": (page - 1) * PAGE_SIZE}).fetchall()


# ── performance_metrics (FR-14) ─────────────────────────────────────────────────────────────────

# Locks the deliverable row for the rest of the transaction and returns it only if it is an approved
# deliverable of this (active) creator. Concurrent snapshot writes for the same deliverable wait here.
LOCK_APPROVED_DELIVERABLE_SQL = """
    SELECT d.deliverable_id, d.approved_at::date AS approved_on, co.status AS collaboration_status,
           CURRENT_DATE AS today
    FROM deliverables d
    JOIN collaborations co ON co.collaboration_id = d.collaboration_id
    JOIN users u           ON u.user_id = co.creator_id AND u.status = 'active'
    WHERE d.deliverable_id = %(deliverable_id)s
      AND co.creator_id = %(creator_id)s
      AND d.status = 'approved'
    FOR NO KEY UPDATE OF d"""

# Same lock for changing an existing snapshot: only the creator's own, only while the collaboration
# is active (after completion the reported numbers are final).
LOCK_EDITABLE_METRIC_SQL = """
    SELECT pm.performance_metric_id, pm.deliverable_id, pm.measured_on
    FROM performance_metrics pm
    JOIN deliverables d    ON d.deliverable_id = pm.deliverable_id
    JOIN collaborations co ON co.collaboration_id = d.collaboration_id
    JOIN users u           ON u.user_id = co.creator_id AND u.status = 'active'
    WHERE pm.performance_metric_id = %(metric_id)s
      AND co.creator_id = %(creator_id)s
      AND co.status = 'active'
    FOR NO KEY UPDATE OF d"""

SAME_DAY_SNAPSHOT_SQL = """
    SELECT performance_metric_id
    FROM performance_metrics
    WHERE deliverable_id = %(deliverable_id)s AND measured_on = %(measured_on)s"""

PREVIOUS_SNAPSHOT_SQL = """
    SELECT measured_on, views, likes, comments, clicks
    FROM performance_metrics
    WHERE deliverable_id = %(deliverable_id)s AND measured_on < %(measured_on)s
    ORDER BY measured_on DESC
    LIMIT 1"""

NEXT_SNAPSHOT_SQL = """
    SELECT measured_on, views, likes, comments, clicks
    FROM performance_metrics
    WHERE deliverable_id = %(deliverable_id)s AND measured_on > %(measured_on)s
    ORDER BY measured_on
    LIMIT 1"""

INSERT_METRIC_SQL = """
    INSERT INTO performance_metrics (deliverable_id, measured_on, views, likes, comments, clicks)
    VALUES (%(deliverable_id)s, %(measured_on)s, %(views)s, %(likes)s, %(comments)s, %(clicks)s)
    RETURNING performance_metric_id"""

UPDATE_METRIC_SQL = """
    UPDATE performance_metrics
    SET views = %(views)s, likes = %(likes)s, comments = %(comments)s, clicks = %(clicks)s,
        recorded_at = now()
    WHERE performance_metric_id = %(metric_id)s
    RETURNING performance_metric_id"""

DELETE_METRIC_SQL = """
    DELETE FROM performance_metrics pm
    USING deliverables d, collaborations co, users u
    WHERE pm.performance_metric_id = %(metric_id)s
      AND d.deliverable_id = pm.deliverable_id
      AND co.collaboration_id = d.collaboration_id
      AND u.user_id = co.creator_id AND u.status = 'active'
      AND co.creator_id = %(creator_id)s
      AND co.status = 'active'
    RETURNING pm.performance_metric_id, pm.deliverable_id"""

# Newest snapshot first (the one the reports use), 20 per page (NFR-06).
METRICS_SQL = """
    SELECT performance_metric_id, measured_on, views, likes, comments, clicks, recorded_at,
           ROUND(100.0 * (likes::bigint + comments) / NULLIF(views, 0), 2) AS engagement_rate,
           COUNT(*) OVER () AS total_rows
    FROM performance_metrics
    WHERE deliverable_id = %(deliverable_id)s
    ORDER BY measured_on DESC
    LIMIT %(limit)s OFFSET %(offset)s"""


def _check_running_totals(conn, deliverable_id, measured_on, values):
    """Cumulative totals never go down: previous snapshot <= new values <= next snapshot."""
    key = {"deliverable_id": deliverable_id, "measured_on": measured_on}
    previous = conn.execute(PREVIOUS_SNAPSHOT_SQL, key).fetchone()
    following = conn.execute(NEXT_SNAPSHOT_SQL, key).fetchone()
    for field in METRIC_FIELDS:
        if previous and values[field] < previous[field]:
            raise MetricRejected(field, f"Must be at least {previous[field]:,}: the snapshot of "
                                        f"{previous['measured_on']} already has {previous[field]:,}, "
                                        f"and the numbers are running totals.")
        if following and values[field] > following[field]:
            raise MetricRejected(field, f"Must be at most {following[field]:,}: the later snapshot of "
                                        f"{following['measured_on']} has {following[field]:,}.")


def add_metric(conn, creator_id, deliverable_id, measured_on, views, likes, comments, clicks):
    """C (FR-14): one cumulative snapshot. Returns {"performance_metric_id"}, None if the deliverable
    is not an approved deliverable of this creator, or raises MetricRejected (field + message)."""
    values = {"views": views, "likes": likes, "comments": comments, "clicks": clicks}
    try:
        with conn.transaction():
            target = conn.execute(LOCK_APPROVED_DELIVERABLE_SQL, {
                "deliverable_id": deliverable_id, "creator_id": creator_id}).fetchone()
            if target is None:
                return None
            if measured_on < target["approved_on"] or measured_on > target["today"]:
                raise MetricRejected("measured_on", f"Choose a day between the approval day "
                                                    f"({target['approved_on']}) and today ({target['today']}).")
            if conn.execute(SAME_DAY_SNAPSHOT_SQL, {"deliverable_id": deliverable_id,
                                                    "measured_on": measured_on}).fetchone():
                raise MetricRejected("measured_on", f"There is already a snapshot for {measured_on}; "
                                                    f"edit that one instead.")
            _check_running_totals(conn, deliverable_id, measured_on, values)
            return conn.execute(INSERT_METRIC_SQL, {"deliverable_id": deliverable_id,
                                                    "measured_on": measured_on, **values}).fetchone()
    except errors.UniqueViolation as err:            # only reachable without the lock; kept as a safety net
        raise MetricRejected("measured_on", f"There is already a snapshot for {measured_on}.") from err


def update_metric(conn, creator_id, metric_id, views, likes, comments, clicks):
    """U (FR-14): correct the numbers of one snapshot (its day stays). Returns a row or None,
    or raises MetricRejected when the new numbers break the running-total order."""
    values = {"views": views, "likes": likes, "comments": comments, "clicks": clicks}
    with conn.transaction():
        target = conn.execute(LOCK_EDITABLE_METRIC_SQL, {
            "metric_id": metric_id, "creator_id": creator_id}).fetchone()
        if target is None:
            return None
        _check_running_totals(conn, target["deliverable_id"], target["measured_on"], values)
        return conn.execute(UPDATE_METRIC_SQL, {"metric_id": metric_id, **values}).fetchone()


def delete_metric(conn, creator_id, metric_id):
    """D (FR-14): delete one own snapshot while the collaboration is active. Removing a snapshot
    keeps the remaining ones in order. Returns {"performance_metric_id", "deliverable_id"} or None."""
    return conn.execute(DELETE_METRIC_SQL, {"creator_id": creator_id, "metric_id": metric_id}).fetchone()


def list_metrics(conn, deliverable_id, page=1):
    """R: one page of the snapshots of one deliverable, newest first."""
    return conn.execute(METRICS_SQL, {"deliverable_id": deliverable_id, "limit": PAGE_SIZE,
                                      "offset": (page - 1) * PAGE_SIZE}).fetchall()


# ── complex queries Q-06, Q-07 and the data their pages need ────────────────────────────────────

AWAITING_REVIEW_SQL = """
    SELECT COUNT(*) AS waiting
    FROM deliverables d
    JOIN collaborations co ON co.collaboration_id = d.collaboration_id AND co.status = 'active'
    JOIN campaigns ca      ON ca.campaign_id = co.campaign_id
    WHERE ca.brand_id = %(brand_id)s AND d.status = 'submitted'"""

# The campaigns a brand can pick on the Q-06 page, with how many creators have metrics in each.
REPORT_CAMPAIGNS_SQL = """
    SELECT ca.campaign_id, ca.title, ca.status,
           COUNT(DISTINCT co.creator_id) AS measured_creators
    FROM campaigns ca
    LEFT JOIN collaborations co ON co.campaign_id = ca.campaign_id
         AND EXISTS (SELECT 1
                     FROM deliverables d
                     JOIN performance_metrics pm ON pm.deliverable_id = d.deliverable_id
                     WHERE d.collaboration_id = co.collaboration_id AND d.status = 'approved')
    WHERE ca.brand_id = %(brand_id)s
    GROUP BY ca.campaign_id
    ORDER BY COUNT(DISTINCT co.creator_id) DESC, ca.title, ca.campaign_id"""

BRANDS_SQL = """
    SELECT b.brand_id, b.company_name
    FROM brands b
    ORDER BY b.company_name, b.brand_id"""

CAMPAIGN_SQL = """
    SELECT ca.campaign_id, ca.brand_id, ca.title, ca.status, b.company_name AS brand
    FROM campaigns ca
    JOIN brands b ON b.brand_id = ca.brand_id
    WHERE ca.campaign_id = %(campaign_id)s"""

# The campaign-wide engagement Q-06 compares against, for the page header (same latest-snapshot rule).
CAMPAIGN_ENGAGEMENT_SQL = """
    WITH latest AS (
        SELECT co.creator_id, pm.views, pm.likes, pm.comments, pm.clicks
        FROM campaigns ca
        JOIN collaborations co      ON co.campaign_id = ca.campaign_id
        JOIN deliverables d         ON d.collaboration_id = co.collaboration_id AND d.status = 'approved'
        JOIN performance_metrics pm ON pm.deliverable_id = d.deliverable_id
        WHERE ca.campaign_id = %(campaign_id)s
          AND ca.brand_id = %(brand_id)s
          AND pm.measured_on = (SELECT MAX(p2.measured_on)
                                FROM performance_metrics p2
                                WHERE p2.deliverable_id = d.deliverable_id)
    )
    SELECT COUNT(DISTINCT creator_id)                                    AS measured_creators,
           COALESCE(SUM(views), 0)                                       AS views,
           COALESCE(SUM(likes::bigint + comments), 0)                    AS interactions,
           COALESCE(SUM(clicks), 0)                                      AS clicks,
           ROUND(100.0 * SUM(likes::bigint + comments) / NULLIF(SUM(views), 0), 2) AS campaign_rate
    FROM latest"""


def count_awaiting_review(conn, brand_id):
    """Submitted deliverables of active collaborations that wait for this brand's review."""
    return conn.execute(AWAITING_REVIEW_SQL, {"brand_id": brand_id}).fetchone()["waiting"]


def report_campaigns(conn, brand_id):
    return conn.execute(REPORT_CAMPAIGNS_SQL, {"brand_id": brand_id}).fetchall()


def list_brands(conn):
    """All brands, for the admin's brand choice on the report pages."""
    return conn.execute(BRANDS_SQL).fetchall()


def get_campaign(conn, campaign_id):
    return conn.execute(CAMPAIGN_SQL, {"campaign_id": campaign_id}).fetchone()


def campaign_engagement(conn, brand_id, campaign_id):
    return conn.execute(CAMPAIGN_ENGAGEMENT_SQL, {"brand_id": brand_id, "campaign_id": campaign_id}).fetchone()


def overdue_deliverables(conn, brand_id, page=1):
    """Q-07 (FR-11, FR-12): one page of a brand's overdue deliverables with revision rounds.
    Every row carries total_rows (the number of overdue deliverables on all pages)."""
    return conn.execute(Q07_SQL, {"brand_id": brand_id, "limit": PAGE_SIZE,
                                  "offset": (page - 1) * PAGE_SIZE}).fetchall()


def above_average_engagement(conn, brand_id, campaign_id, page=1):
    """Q-06 (FR-14, FR-15): one page of the creators of a campaign whose engagement rate is above
    the campaign's engagement rate. Returns no rows for another brand's campaign."""
    return conn.execute(Q06_SQL, {"brand_id": brand_id, "campaign_id": campaign_id,
                                  "limit": PAGE_SIZE, "offset": (page - 1) * PAGE_SIZE}).fetchall()
