-- Fixed niche list (owner: Derya Karadeniz). Run after schema.sql.
-- Safe to run more than once: existing niches are skipped.
INSERT INTO niches (name) VALUES
    ('fitness'), ('food'), ('beauty'), ('gaming'), ('travel'),
    ('tech'), ('fashion'), ('music'), ('education'), ('lifestyle'),
    ('sports'), ('finance'), ('parenting'), ('automotive'), ('art')
ON CONFLICT (name) DO NOTHING;
