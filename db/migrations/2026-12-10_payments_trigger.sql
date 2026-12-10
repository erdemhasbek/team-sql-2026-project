-- Milestone 3 change to the payments trigger (owner: Emir Selim İslam).
-- For a database created with the Milestone 2 schema.sql: run this file once instead of
-- re-creating the database. A database created with the current schema.sql already has it.
--   psql -d teamsql -f db/migrations/2026-12-10_payments_trigger.sql
-- New rule: the amount and the collaboration of a payment never change (only the status / note
-- of a pending payment). The trigger trg_protect_final_payments keeps using this function.

CREATE OR REPLACE FUNCTION protect_final_payments() RETURNS trigger AS $$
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
