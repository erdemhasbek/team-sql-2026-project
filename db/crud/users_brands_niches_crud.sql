-- Raw SQL CRUD operations for the tables users, brands, and niches (owner: Derya Karadeniz).
-- Covers FR-01 (registration & login lookup), FR-02 (brand profile management), and
-- FR-16 (admin account suspension & reactivation).
-- Note: niches is a fixed reference table loaded by the seed script, so only READ is performed on it.
--
-- Prerequisite: schema.sql and seed.py have been run.
-- The whole file runs inside ONE transaction that ends with ROLLBACK, so the database is left
-- exactly as it was.
--
-- How to run:
--   psql:    psql -d teamsql -f db/crud/users_brands_niches_crud.sql
--   pgAdmin: select and run (F5) from BEGIN to ROLLBACK.

BEGIN;

-- 0. Store demo user_id in a temporary table
CREATE TEMP TABLE demo (
    user_id integer
);

-- ═══════════════════ CREATE user & brand profile (FR-01, FR-02) ═══════════════════
-- 1. CREATE · register a new brand user account (email must be lowercase per CHECK constraint)
INSERT INTO users (email, password_hash, role, status)
VALUES ('demo.brand@example.com', '$2b$12$demoHashedPasswordForCrudTest000000000000000', 'brand', 'active')
RETURNING user_id, email, role, status, created_at;

INSERT INTO demo (user_id)
SELECT user_id FROM users WHERE email = 'demo.brand@example.com';

-- 2. CREATE · create the corresponding brand profile (ISA disjoint 1:1 subtype)
--    The composite FK (brand_id, role) guarantees that only a user with role = 'brand' can have a brand row.
INSERT INTO brands (brand_id, role, company_name, industry, website, description)
SELECT user_id, 'brand', 'Derya Studio Co.', 'Technology', 'https://deryastudio.example.com', 'Sample brand profile'
FROM demo
RETURNING brand_id, role, company_name, industry, website, description;

-- ═══════════════════ READ users, brands & niches (FR-01, FR-02) ═══════════════════
-- 3. READ · login lookup by lowercase email (FR-01)
SELECT user_id, email, password_hash, role, status
FROM users
WHERE email = lower('Demo.Brand@Example.com');

-- 4. READ · fetch brand profile joined with user account details (FR-02)
SELECT u.user_id, u.email, u.status, b.company_name, b.industry, b.website, b.description
FROM users u
JOIN brands b ON b.brand_id = u.user_id
WHERE u.user_id = (SELECT user_id FROM demo);

-- 5. READ · list all predefined reference niches alphabetically
SELECT niche_id, name
FROM niches
ORDER BY name;

-- ═══════════════════ UPDATE brand profile & user status (FR-02, FR-16) ═══════════════════
-- 6. UPDATE · brand updates its profile fields (FR-02)
UPDATE brands
SET website = 'https://updated-deryastudio.example.com',
    description = 'Updated brand description'
WHERE brand_id = (SELECT user_id FROM demo)
RETURNING brand_id, company_name, website, description;

-- 7. UPDATE · admin suspends an active user account (FR-16)
UPDATE users
SET status = 'suspended'
WHERE user_id = (SELECT user_id FROM demo) AND status = 'active'
RETURNING user_id, email, status;

-- 8. UPDATE · admin reactivates a suspended user account (FR-16)
UPDATE users
SET status = 'active'
WHERE user_id = (SELECT user_id FROM demo) AND status = 'suspended'
RETURNING user_id, email, status;

-- ═══════════════════ DELETE demo account (cascades to brands) ═══════════════════
-- 9. DELETE · remove the demo brand user (ON DELETE CASCADE removes the child row in brands)
DELETE FROM users
WHERE user_id = (SELECT user_id FROM demo)
RETURNING user_id, email, role;

-- Verify cascade deletion in brands (0 rows returned)
SELECT * FROM brands WHERE brand_id = (SELECT user_id FROM demo);

-- Undo everything above: the seed data is unchanged
ROLLBACK;