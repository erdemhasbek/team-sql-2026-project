-- TeamSQL · Creator–Brand Collaboration Platform
-- schema.sql — Milestone 2 final design.
-- Creates all 13 tables on an empty PostgreSQL database (NFR-07).
-- Run: psql -d <db> -f schema.sql
--
-- Rules that span several rows or tables (state transitions, payment cap, budget cap, etc.)
-- are checked by the application inside transactions (with row locks) and, since Milestone 4,
-- again by the guard triggers of each section, so SQL that bypasses the application is refused too.

BEGIN;

DROP TABLE IF EXISTS performance_metrics, revision_requests, deliverables, payments,
    collaborations, invitations, applications, campaigns, creator_niches,
    creators, niches, brands, users CASCADE;
DROP FUNCTION IF EXISTS protect_final_payments() CASCADE;

-- ── Accounts ───────────────────────────────────────────── Derya Karadeniz
CREATE TABLE users (
    user_id        SERIAL PRIMARY KEY,
    email          VARCHAR(255) NOT NULL UNIQUE
                   CHECK (email = lower(email)),                 -- case-insensitive uniqueness
    password_hash  VARCHAR(255) NOT NULL,                        -- bcrypt hash (NFR-01)
    role           VARCHAR(10)  NOT NULL CHECK (role IN ('admin', 'brand', 'creator')),
    status         VARCHAR(10)  NOT NULL DEFAULT 'active'
                   CHECK (status IN ('active', 'suspended')),
    created_at     TIMESTAMPTZ  NOT NULL DEFAULT now(),
    UNIQUE (user_id, role)                                       -- target of the ISA composite FKs
);

-- ISA, disjoint: a brand row can only belong to a user whose role is 'brand'.
-- Participation is optional (0..1): a brand user without a profile cannot
-- create campaigns, because campaigns.brand_id references this table.
CREATE TABLE brands (
    brand_id      INTEGER PRIMARY KEY,
    role          VARCHAR(10) NOT NULL DEFAULT 'brand' CHECK (role = 'brand'),
    company_name  VARCHAR(150) NOT NULL,
    industry      VARCHAR(80)  NOT NULL,
    website       VARCHAR(255),
    description   TEXT,
    FOREIGN KEY (brand_id, role) REFERENCES users (user_id, role) ON DELETE CASCADE
);

-- Reference list, loaded by the seed script. Admins can add, rename and delete niches in the
-- application; a niche still used by creator_niches or campaigns cannot be deleted (RESTRICT).
CREATE TABLE niches (
    niche_id  SERIAL PRIMARY KEY,
    name      VARCHAR(60) NOT NULL UNIQUE
);

-- ── Creators and campaigns ─────────────────────────────── Şükriye Ceren Örekli
-- ISA, disjoint: a creator row can only belong to a user whose role is 'creator'.
CREATE TABLE creators (
    creator_id      INTEGER PRIMARY KEY,
    role            VARCHAR(10) NOT NULL DEFAULT 'creator' CHECK (role = 'creator'),
    display_name    VARCHAR(100) NOT NULL,
    bio             TEXT,
    main_platform   VARCHAR(20)  NOT NULL
                    CHECK (main_platform IN ('instagram', 'youtube', 'tiktok', 'twitch', 'x', 'other')),
    follower_count  INTEGER NOT NULL DEFAULT 0 CHECK (follower_count >= 0),
    FOREIGN KEY (creator_id, role) REFERENCES users (user_id, role) ON DELETE CASCADE
);

-- Resolves the M:N relationship Creator–Niche.
CREATE TABLE creator_niches (
    creator_id  INTEGER NOT NULL REFERENCES creators (creator_id) ON DELETE CASCADE,
    niche_id    INTEGER NOT NULL REFERENCES niches (niche_id) ON DELETE RESTRICT,
    PRIMARY KEY (creator_id, niche_id)
);

CREATE TABLE campaigns (
    campaign_id   SERIAL PRIMARY KEY,
    brand_id      INTEGER NOT NULL REFERENCES brands (brand_id) ON DELETE RESTRICT,
    niche_id      INTEGER NOT NULL REFERENCES niches (niche_id) ON DELETE RESTRICT,
    title         VARCHAR(150)  NOT NULL,
    requirements  TEXT          NOT NULL,
    budget        NUMERIC(12,2) NOT NULL CHECK (budget > 0),
    start_date    DATE          NOT NULL,
    end_date      DATE          NOT NULL,
    status        VARCHAR(10)   NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    created_at    TIMESTAMPTZ   NOT NULL DEFAULT now(),
    CHECK (end_date >= start_date)
);

-- Database guards (Milestone 4): the application checks these rules first and shows a message;
-- the triggers make PostgreSQL refuse the same changes when SQL bypasses the application.
-- A campaign's budget never falls below the agreed fees already committed in it. The row lock of
-- the UPDATE makes a concurrent acceptance (which locks the campaign row too) wait.
CREATE OR REPLACE FUNCTION guard_campaign_budget() RETURNS trigger AS $$
DECLARE
    committed NUMERIC;
BEGIN
    SELECT COALESCE(SUM(agreed_fee), 0) INTO committed
    FROM collaborations WHERE campaign_id = NEW.campaign_id AND status <> 'cancelled';
    IF NEW.budget < committed THEN
        RAISE EXCEPTION 'campaign %: budget % is below the committed fees %', NEW.campaign_id, NEW.budget, committed;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_guard_campaign_budget
    BEFORE UPDATE OF budget ON campaigns
    FOR EACH ROW WHEN (NEW.budget < OLD.budget) EXECUTE FUNCTION guard_campaign_budget();

-- A closed campaign keeps no pending application or invitation (FR-04). Checked at COMMIT, so the
-- application may close the campaign and cancel its requests in either order in one transaction.
CREATE OR REPLACE FUNCTION guard_closed_campaign() RETURNS trigger AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM campaigns WHERE campaign_id = NEW.campaign_id AND status = 'closed')
       AND (EXISTS (SELECT 1 FROM applications WHERE campaign_id = NEW.campaign_id AND status = 'pending')
            OR EXISTS (SELECT 1 FROM invitations WHERE campaign_id = NEW.campaign_id AND status = 'pending')) THEN
        RAISE EXCEPTION 'campaign % is closed but still has pending requests', NEW.campaign_id;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

CREATE CONSTRAINT TRIGGER trg_guard_closed_campaign
    AFTER UPDATE OF status ON campaigns DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW WHEN (NEW.status = 'closed') EXECUTE FUNCTION guard_closed_campaign();

-- ── Matching ───────────────────────────────────────────── Erdem Hasbek
-- Transitions: pending -> accepted | rejected | withdrawn | cancelled. All non-pending states are final.
-- resolved_at = moment the request left 'pending', whatever the outcome.
CREATE TABLE applications (
    application_id  SERIAL PRIMARY KEY,
    campaign_id     INTEGER NOT NULL REFERENCES campaigns (campaign_id) ON DELETE RESTRICT,
    creator_id      INTEGER NOT NULL REFERENCES creators (creator_id) ON DELETE RESTRICT,
    proposed_fee    NUMERIC(12,2) NOT NULL CHECK (proposed_fee > 0),
    cover_note      TEXT,
    status          VARCHAR(12) NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'accepted', 'rejected', 'withdrawn', 'cancelled')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at     TIMESTAMPTZ,
    UNIQUE (campaign_id, creator_id),                            -- one application per pair (FR-06)
    UNIQUE (application_id, campaign_id, creator_id),            -- target of collaborations' composite FK
    CHECK ((status = 'pending') = (resolved_at IS NULL)),
    CHECK (resolved_at >= created_at)
);

-- Transitions: pending -> accepted | declined | cancelled. All non-pending states are final.
CREATE TABLE invitations (
    invitation_id  SERIAL PRIMARY KEY,
    campaign_id    INTEGER NOT NULL REFERENCES campaigns (campaign_id) ON DELETE RESTRICT,
    creator_id     INTEGER NOT NULL REFERENCES creators (creator_id) ON DELETE RESTRICT,
    offered_fee    NUMERIC(12,2) NOT NULL CHECK (offered_fee > 0),
    message        TEXT,
    status         VARCHAR(12) NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending', 'accepted', 'declined', 'cancelled')),
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at    TIMESTAMPTZ,
    UNIQUE (campaign_id, creator_id),                            -- one invitation per pair
    UNIQUE (invitation_id, campaign_id, creator_id),             -- target of collaborations' composite FK
    CHECK ((status = 'pending') = (resolved_at IS NULL)),
    CHECK (resolved_at >= created_at)
);

-- Database guards (Milestone 4) for applications and invitations (one function for both tables).
--   INSERT: a new pending request needs an open campaign and a pair without a collaboration; it locks
--           the campaign row FOR SHARE, so it waits for a running accept or close (FR-06, FR-08).
--   UPDATE: campaign and creator never change; a request that is no longer pending is final; a changed
--           fee stays within the campaign budget (FR-06 – FR-09).
--   DELETE: only a pending request (FR-06, FR-08); answered requests stay as history.
CREATE OR REPLACE FUNCTION guard_request() RETURNS trigger AS $$
DECLARE
    camp RECORD;
    fee  NUMERIC;
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.status <> 'pending' THEN
            RAISE EXCEPTION '%: only a pending request can be deleted (this one is %)', TG_TABLE_NAME, OLD.status;
        END IF;
        RETURN OLD;
    END IF;
    IF TG_OP = 'UPDATE' THEN
        IF NEW.campaign_id <> OLD.campaign_id OR NEW.creator_id <> OLD.creator_id THEN
            RAISE EXCEPTION '%: campaign and creator of a request cannot change', TG_TABLE_NAME;
        END IF;
        IF OLD.status <> 'pending' THEN
            RAISE EXCEPTION '%: this request is % and cannot be changed', TG_TABLE_NAME, OLD.status;
        END IF;
    END IF;
    fee := COALESCE(to_jsonb(NEW) ->> 'proposed_fee', to_jsonb(NEW) ->> 'offered_fee')::NUMERIC;
    IF TG_OP = 'UPDATE' THEN
        IF fee <> COALESCE(to_jsonb(OLD) ->> 'proposed_fee', to_jsonb(OLD) ->> 'offered_fee')::NUMERIC
           AND fee > (SELECT budget FROM campaigns WHERE campaign_id = NEW.campaign_id) THEN
            RAISE EXCEPTION '%: fee % is higher than the campaign budget', TG_TABLE_NAME, fee;
        END IF;
        RETURN NEW;
    END IF;
    SELECT status, budget INTO camp FROM campaigns WHERE campaign_id = NEW.campaign_id FOR SHARE;
    IF fee > camp.budget THEN
        RAISE EXCEPTION '%: fee % is higher than the campaign budget %', TG_TABLE_NAME, fee, camp.budget;
    END IF;
    IF NEW.status = 'pending' THEN
        IF camp.status <> 'open' THEN
            RAISE EXCEPTION '%: campaign % is closed', TG_TABLE_NAME, NEW.campaign_id;
        END IF;
        IF EXISTS (SELECT 1 FROM collaborations
                   WHERE campaign_id = NEW.campaign_id AND creator_id = NEW.creator_id) THEN
            RAISE EXCEPTION '%: this creator already has a collaboration in campaign %', TG_TABLE_NAME, NEW.campaign_id;
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_guard_application BEFORE INSERT OR UPDATE OR DELETE ON applications
    FOR EACH ROW EXECUTE FUNCTION guard_request();
CREATE TRIGGER trg_guard_invitation BEFORE INSERT OR UPDATE OR DELETE ON invitations
    FOR EACH ROW EXECUTE FUNCTION guard_request();

-- ── Collaborations and money ───────────────────────────── Emir Selim İslam
-- Exactly one source: the accepted application OR the accepted invitation.
-- The composite FKs guarantee that the source belongs to the same campaign and creator.
-- Transitions: active -> completed | cancelled. Both are final.
CREATE TABLE collaborations (
    collaboration_id  SERIAL PRIMARY KEY,
    campaign_id       INTEGER NOT NULL REFERENCES campaigns (campaign_id) ON DELETE RESTRICT,
    creator_id        INTEGER NOT NULL REFERENCES creators (creator_id) ON DELETE RESTRICT,
    application_id    INTEGER UNIQUE,
    invitation_id     INTEGER UNIQUE,
    agreed_fee        NUMERIC(12,2) NOT NULL CHECK (agreed_fee > 0),   -- copied from the accepted offer
    status            VARCHAR(10) NOT NULL DEFAULT 'active'
                      CHECK (status IN ('active', 'completed', 'cancelled')),
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at          TIMESTAMPTZ,
    UNIQUE (campaign_id, creator_id),                            -- at most one collaboration per pair
    FOREIGN KEY (application_id, campaign_id, creator_id)
        REFERENCES applications (application_id, campaign_id, creator_id) ON DELETE RESTRICT,
    FOREIGN KEY (invitation_id, campaign_id, creator_id)
        REFERENCES invitations (invitation_id, campaign_id, creator_id) ON DELETE RESTRICT,
    CHECK (num_nonnulls(application_id, invitation_id) = 1),
    CHECK ((status = 'active') = (ended_at IS NULL)),
    CHECK (ended_at >= created_at)
);

-- Transitions: pending -> paid | failed. Both are final.
-- Cap "paid + pending <= agreed_fee" spans rows: enforced in one transaction with
-- SELECT ... FOR UPDATE on the collaboration row (NFR-08).
CREATE TABLE payments (
    payment_id        SERIAL PRIMARY KEY,
    collaboration_id  INTEGER NOT NULL REFERENCES collaborations (collaboration_id) ON DELETE RESTRICT,
    amount            NUMERIC(12,2) NOT NULL CHECK (amount > 0),
    status            VARCHAR(10) NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'paid', 'failed')),
    note              TEXT,
    recorded_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    paid_at           TIMESTAMPTZ,
    CHECK ((status = 'paid') = (paid_at IS NOT NULL)),
    CHECK (paid_at >= recorded_at)
);

-- Financial records: a paid payment can never be deleted, and a payment that is
-- no longer pending (paid or failed) can never be changed.
-- Milestone 3: the amount and the collaboration of a payment never change either (only the
-- status / note of a pending payment). Otherwise a pending payment could be moved to another
-- collaboration or enlarged with plain SQL, around the "paid + pending <= agreed_fee" check (NFR-08).
CREATE FUNCTION protect_final_payments() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.status = 'paid' THEN
            RAISE EXCEPTION 'payment % is paid and cannot be deleted', OLD.payment_id;
        END IF;
        RETURN OLD;
    END IF;
    IF OLD.status <> 'pending' THEN
        RAISE EXCEPTION 'payment % is % and cannot be changed', OLD.payment_id, OLD.status;
    END IF;
    IF NEW.amount <> OLD.amount OR NEW.collaboration_id <> OLD.collaboration_id THEN
        RAISE EXCEPTION
            'payment %: amount and collaboration cannot be changed, record a new payment instead',
            OLD.payment_id;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_protect_final_payments
    BEFORE UPDATE OR DELETE ON payments
    FOR EACH ROW EXECUTE FUNCTION protect_final_payments();

-- Database guards (Milestone 4) for collaborations and payments.
--   INSERT collaboration: the source request is accepted, the agreed fee is its fee, and the committed
--           fees of the campaign stay within its budget (the campaign row is locked FOR UPDATE).
--   UPDATE collaboration: only status and ended_at change, and only while the collaboration is active.
CREATE OR REPLACE FUNCTION guard_collaboration() RETURNS trigger AS $$
DECLARE
    src_status TEXT;
    src_fee    NUMERIC;
    budget     NUMERIC;
    committed  NUMERIC;
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF (NEW.campaign_id, NEW.creator_id, NEW.agreed_fee, NEW.created_at)
               IS DISTINCT FROM (OLD.campaign_id, OLD.creator_id, OLD.agreed_fee, OLD.created_at)
           OR NEW.application_id IS DISTINCT FROM OLD.application_id
           OR NEW.invitation_id IS DISTINCT FROM OLD.invitation_id THEN
            RAISE EXCEPTION 'collaboration %: only status and ended_at can change', OLD.collaboration_id;
        END IF;
        IF OLD.status <> 'active' THEN
            RAISE EXCEPTION 'collaboration % is % and cannot be changed', OLD.collaboration_id, OLD.status;
        END IF;
        RETURN NEW;
    END IF;
    IF NEW.application_id IS NOT NULL THEN
        SELECT status, proposed_fee INTO src_status, src_fee FROM applications WHERE application_id = NEW.application_id;
    ELSE
        SELECT status, offered_fee INTO src_status, src_fee FROM invitations WHERE invitation_id = NEW.invitation_id;
    END IF;
    IF src_status IS DISTINCT FROM 'accepted' THEN
        RAISE EXCEPTION 'a collaboration needs an accepted application or invitation';
    END IF;
    IF NEW.agreed_fee <> src_fee THEN
        RAISE EXCEPTION 'agreed fee % differs from the accepted fee %', NEW.agreed_fee, src_fee;
    END IF;
    IF NEW.status <> 'cancelled' THEN
        SELECT c.budget INTO budget FROM campaigns c WHERE c.campaign_id = NEW.campaign_id FOR UPDATE;
        SELECT COALESCE(SUM(agreed_fee), 0) INTO committed
        FROM collaborations WHERE campaign_id = NEW.campaign_id AND status <> 'cancelled';
        IF committed + NEW.agreed_fee > budget THEN
            RAISE EXCEPTION 'campaign %: committed % + fee % would exceed the budget %',
                NEW.campaign_id, committed, NEW.agreed_fee, budget;
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_guard_collaboration BEFORE INSERT OR UPDATE ON collaborations
    FOR EACH ROW EXECUTE FUNCTION guard_collaboration();

-- FR-10 at COMMIT: a completed collaboration has deliverables and all are approved; a cancelled one has
-- no approved deliverable and no pending payment. The deliverables side has the matching check
-- (guard_deliverable_collaboration).
CREATE OR REPLACE FUNCTION guard_collaboration_end() RETURNS trigger AS $$
DECLARE
    st TEXT;
BEGIN
    SELECT status INTO st FROM collaborations WHERE collaboration_id = NEW.collaboration_id;
    IF st = 'completed' AND (NOT EXISTS (SELECT 1 FROM deliverables WHERE collaboration_id = NEW.collaboration_id)
                             OR EXISTS (SELECT 1 FROM deliverables WHERE collaboration_id = NEW.collaboration_id
                                                                     AND status <> 'approved')) THEN
        RAISE EXCEPTION 'collaboration %: completed only when it has deliverables and all are approved',
            NEW.collaboration_id;
    END IF;
    IF st = 'cancelled' AND EXISTS (SELECT 1 FROM deliverables WHERE collaboration_id = NEW.collaboration_id
                                                                 AND status = 'approved') THEN
        RAISE EXCEPTION 'collaboration %: cannot be cancelled after a deliverable was approved', NEW.collaboration_id;
    END IF;
    IF st = 'cancelled' AND EXISTS (SELECT 1 FROM payments WHERE collaboration_id = NEW.collaboration_id
                                                             AND status = 'pending') THEN
        RAISE EXCEPTION 'collaboration %: a cancelled collaboration keeps no pending payment', NEW.collaboration_id;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

CREATE CONSTRAINT TRIGGER trg_guard_collaboration_end
    AFTER INSERT OR UPDATE OF status ON collaborations DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW WHEN (NEW.status <> 'active') EXECUTE FUNCTION guard_collaboration_end();

-- New payments: paid + pending never exceed the agreed fee, and no pending payment on a cancelled
-- collaboration (FR-13, NFR-08). The collaboration row is locked, so two inserts run one after the other.
CREATE OR REPLACE FUNCTION guard_payment_cap() RETURNS trigger AS $$
DECLARE
    co   RECORD;
    used NUMERIC;
BEGIN
    SELECT agreed_fee, status INTO co FROM collaborations
    WHERE collaboration_id = NEW.collaboration_id FOR UPDATE;
    IF NEW.status = 'pending' AND co.status = 'cancelled' THEN
        RAISE EXCEPTION 'collaboration % is cancelled: no new pending payment', NEW.collaboration_id;
    END IF;
    IF NEW.status IN ('paid', 'pending') THEN
        SELECT COALESCE(SUM(amount), 0) INTO used FROM payments
        WHERE collaboration_id = NEW.collaboration_id AND status IN ('paid', 'pending');
        IF used + NEW.amount > co.agreed_fee THEN
            RAISE EXCEPTION 'collaboration %: paid + pending % + % would exceed the agreed fee %',
                NEW.collaboration_id, used, NEW.amount, co.agreed_fee;
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_guard_payment_cap BEFORE INSERT ON payments
    FOR EACH ROW EXECUTE FUNCTION guard_payment_cap();

-- ── Deliverables and results ───────────────────────────── Alperen Sağlam
-- Transitions: pending -> submitted -> approved | revision_requested;
--              revision_requested -> submitted. 'approved' is final.
-- Only a 'pending' (never submitted) deliverable can be deleted (FR-11).
CREATE TABLE deliverables (
    deliverable_id    SERIAL PRIMARY KEY,
    collaboration_id  INTEGER NOT NULL REFERENCES collaborations (collaboration_id) ON DELETE RESTRICT,
    title             VARCHAR(150) NOT NULL,
    description       TEXT,
    due_date          DATE NOT NULL,
    content_url       VARCHAR(500),
    status            VARCHAR(20) NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'submitted', 'revision_requested', 'approved')),
    submitted_at      TIMESTAMPTZ,                               -- latest submission
    approved_at       TIMESTAMPTZ,
    CHECK ((status = 'pending') = (content_url IS NULL)),
    CHECK ((status = 'pending') = (submitted_at IS NULL)),
    CHECK ((status = 'approved') = (approved_at IS NOT NULL)),
    CHECK (approved_at >= submitted_at)
);

-- One row per revision round. Inserted in the same transaction that sets
-- deliverables.status = 'revision_requested' (FR-12).
CREATE TABLE revision_requests (
    revision_request_id  SERIAL PRIMARY KEY,
    deliverable_id       INTEGER NOT NULL REFERENCES deliverables (deliverable_id) ON DELETE CASCADE,
    feedback             TEXT NOT NULL,
    requested_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Daily snapshots of CUMULATIVE totals as of measured_on (not daily increments).
-- Reports use the latest snapshot per deliverable and never sum snapshots.
-- Only for approved deliverables (FR-14), checked by the application.
CREATE TABLE performance_metrics (
    performance_metric_id  SERIAL PRIMARY KEY,
    deliverable_id         INTEGER NOT NULL REFERENCES deliverables (deliverable_id) ON DELETE RESTRICT,
    measured_on            DATE    NOT NULL,
    views                  BIGINT  NOT NULL DEFAULT 0 CHECK (views >= 0),
    likes                  INTEGER NOT NULL DEFAULT 0 CHECK (likes >= 0),
    comments               INTEGER NOT NULL DEFAULT 0 CHECK (comments >= 0),
    clicks                 INTEGER NOT NULL DEFAULT 0 CHECK (clicks >= 0),
    recorded_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (deliverable_id, measured_on)
);

-- Database guards (Milestone 4) for deliverables, revision requests and performance metrics.
--   UPDATE deliverable: collaboration never changes; approved is final; status changes only along
--           pending -> submitted -> approved | revision_requested -> submitted (FR-11, FR-12).
--   DELETE deliverable: only while pending (FR-11).
CREATE OR REPLACE FUNCTION guard_deliverable() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.status <> 'pending' THEN
            RAISE EXCEPTION 'deliverable % was already submitted and cannot be deleted', OLD.deliverable_id;
        END IF;
        RETURN OLD;
    END IF;
    IF NEW.collaboration_id <> OLD.collaboration_id THEN
        RAISE EXCEPTION 'deliverable %: the collaboration cannot change', OLD.deliverable_id;
    END IF;
    IF OLD.status = 'approved' THEN
        RAISE EXCEPTION 'deliverable % is approved and cannot be changed', OLD.deliverable_id;
    END IF;
    IF NEW.status <> OLD.status
       AND NEW.status IN ('pending', 'submitted', 'revision_requested', 'approved')    -- others: CHECK refuses
       AND (OLD.status, NEW.status) NOT IN
           (('pending', 'submitted'), ('submitted', 'approved'), ('submitted', 'revision_requested'),
            ('revision_requested', 'submitted')) THEN
        RAISE EXCEPTION 'deliverable %: % -> % is not allowed', OLD.deliverable_id, OLD.status, NEW.status;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_guard_deliverable BEFORE UPDATE OR DELETE ON deliverables
    FOR EACH ROW EXECUTE FUNCTION guard_deliverable();

-- FR-10 from the deliverable side, at COMMIT: no non-approved deliverable in a completed collaboration and
-- no approved one in a cancelled collaboration. FOR SHARE waits for a running complete/cancel, so the two
-- users acting at the same moment cannot both succeed.
CREATE OR REPLACE FUNCTION guard_deliverable_collaboration() RETURNS trigger AS $$
DECLARE
    co_status TEXT;
    d_status  TEXT;
BEGIN
    SELECT status INTO d_status FROM deliverables WHERE deliverable_id = NEW.deliverable_id;
    IF NOT FOUND THEN
        RETURN NULL;                                   -- deleted later in the same transaction
    END IF;
    SELECT status INTO co_status FROM collaborations WHERE collaboration_id = NEW.collaboration_id FOR SHARE;
    IF co_status = 'completed' AND d_status <> 'approved' THEN
        RAISE EXCEPTION 'collaboration % is completed: deliverable % must be approved',
            NEW.collaboration_id, NEW.deliverable_id;
    END IF;
    IF co_status = 'cancelled' AND d_status = 'approved' THEN
        RAISE EXCEPTION 'collaboration % is cancelled: deliverable % cannot be approved',
            NEW.collaboration_id, NEW.deliverable_id;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

CREATE CONSTRAINT TRIGGER trg_guard_deliverable_collaboration
    AFTER INSERT OR UPDATE OF status ON deliverables DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION guard_deliverable_collaboration();

-- A revision round belongs to a deliverable that was submitted at least once and is not newer than its
-- approval (FR-12): an approved deliverable gets no new round.
CREATE OR REPLACE FUNCTION guard_revision_request() RETURNS trigger AS $$
DECLARE
    d RECORD;
BEGIN
    SELECT status, approved_at INTO d FROM deliverables WHERE deliverable_id = NEW.deliverable_id;
    IF d.status = 'pending' THEN
        RAISE EXCEPTION 'deliverable % was never submitted: no revision round', NEW.deliverable_id;
    END IF;
    IF d.status = 'approved' AND NEW.requested_at > d.approved_at THEN
        RAISE EXCEPTION 'deliverable % is approved: no new revision round', NEW.deliverable_id;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_guard_revision_request BEFORE INSERT ON revision_requests
    FOR EACH ROW EXECUTE FUNCTION guard_revision_request();

-- Snapshots (FR-14): only for approved deliverables; cumulative values never go down from one day to the
-- next; once the collaboration is completed, recorded snapshots are final (only newer ones may be added).
-- The deliverable row is locked, so snapshots of one deliverable are written one after the other.
CREATE OR REPLACE FUNCTION guard_metric() RETURNS trigger AS $$
DECLARE
    did  INTEGER := CASE WHEN TG_OP = 'DELETE' THEN OLD.deliverable_id ELSE NEW.deliverable_id END;
    d    RECORD;
    prev RECORD;
    nxt  RECORD;
BEGIN
    SELECT dl.status, co.status AS co_status INTO d
    FROM deliverables dl JOIN collaborations co ON co.collaboration_id = dl.collaboration_id
    WHERE dl.deliverable_id = did
    FOR NO KEY UPDATE OF dl;
    IF TG_OP IN ('UPDATE', 'DELETE') AND d.co_status = 'completed' THEN
        RAISE EXCEPTION 'snapshots of a completed collaboration are final; add a newer one instead';
    END IF;
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    IF d.status <> 'approved' THEN
        RAISE EXCEPTION 'deliverable % is not approved: no performance metrics', NEW.deliverable_id;
    END IF;
    SELECT views, likes, comments, clicks INTO prev FROM performance_metrics
    WHERE deliverable_id = NEW.deliverable_id AND measured_on < NEW.measured_on
      AND performance_metric_id <> NEW.performance_metric_id
    ORDER BY measured_on DESC LIMIT 1;
    IF FOUND AND (NEW.views < prev.views OR NEW.likes < prev.likes
                  OR NEW.comments < prev.comments OR NEW.clicks < prev.clicks) THEN
        RAISE EXCEPTION 'cumulative values cannot be lower than on an earlier day';
    END IF;
    SELECT views, likes, comments, clicks INTO nxt FROM performance_metrics
    WHERE deliverable_id = NEW.deliverable_id AND measured_on > NEW.measured_on
      AND performance_metric_id <> NEW.performance_metric_id
    ORDER BY measured_on LIMIT 1;
    IF FOUND AND (NEW.views > nxt.views OR NEW.likes > nxt.likes
                  OR NEW.comments > nxt.comments OR NEW.clicks > nxt.clicks) THEN
        RAISE EXCEPTION 'cumulative values cannot be higher than on a later day';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_guard_metric BEFORE INSERT OR UPDATE OR DELETE ON performance_metrics
    FOR EACH ROW EXECUTE FUNCTION guard_metric();

-- ── Indexes (PK and UNIQUE columns are indexed automatically) ──
CREATE INDEX idx_creator_niches_niche   ON creator_niches (niche_id);
CREATE INDEX idx_creators_followers     ON creators (follower_count);           -- FR-17
CREATE INDEX idx_creators_platform      ON creators (main_platform);            -- FR-17
CREATE INDEX idx_campaigns_brand        ON campaigns (brand_id);
CREATE INDEX idx_campaigns_status_niche ON campaigns (status, niche_id);        -- FR-05, NFR-04
CREATE INDEX idx_campaigns_budget       ON campaigns (budget);                  -- FR-05, NFR-04
CREATE INDEX idx_campaigns_dates        ON campaigns (start_date, end_date);    -- FR-05, NFR-04
CREATE INDEX idx_applications_creator   ON applications (creator_id);
CREATE INDEX idx_invitations_creator    ON invitations (creator_id);
CREATE INDEX idx_collaborations_creator ON collaborations (creator_id);
CREATE INDEX idx_payments_collab        ON payments (collaboration_id);
CREATE INDEX idx_deliverables_collab    ON deliverables (collaboration_id);
CREATE INDEX idx_revisions_deliverable  ON revision_requests (deliverable_id);

COMMIT;
