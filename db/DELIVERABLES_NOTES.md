# Deliverables, revisions and performance metrics — Milestone 3

Owner: Alperen Sağlam · FR-11, FR-12, FR-14, NFR-06, NFR-07 · tables `deliverables`, `revision_requests`,
`performance_metrics` · complex queries Q-06, Q-07.
The schema is unchanged from Milestone 2 (all new rules are enforced in the SQL statements).

## Files

| File | Content |
|---|---|
| `db/queries/deliverables_repository.py` | Repository module (NFR-07): every SQL statement of the three tables as a constant string, all values bound parameters (NFR-03), no f-strings. Guarded updates for every state change. |
| `db/queries/overdue_deliverables.sql` | Q-07, paged |
| `db/queries/above_average_engagement.sql` | Q-06, paged |
| `routes/deliverables.py` | Flask blueprint `deliverables`: forms, access checks, field-level validation (NFR-06) |
| `templates/deliverables/*.html` | list, collaboration page, deliverable page, metric edit form, Q-06 and Q-07 reports |
| `db/tests/deliverables_tests.sql` | 17 constraint tests (psql, rolled back) |
| `db/tests/deliverables_crud_smoke.py` | 32 checks of every repository function on the seeded database (rolled back) |
| `db/tests/test_deliverables_flask.py` | 22 Flask tests: access (NFR-02), forms (NFR-06), workflow, metrics, Q-06, Q-07, paging |
| `db/tests/deliverables_concurrency_test.py` | 12 checks: two requests on the same deliverable at the same moment |

Integration with the shared skeleton: the blueprint is registered in `routes/__init__.py`; links were
added to the navigation (`base.html`), to the collaboration page (“Open deliverables”) and to the
campaign report Q-05 (“Top creators”, FR-15).

## Routes

The brand and the creator always come from the logged-in user (`g.user`), never from the URL.
Missing row → 404, someone else's row → 403, wrong role → 403, not logged in → redirect to the login page.

| Route | Who | Database operation |
|---|---|---|
| `GET /deliverables?status=&page=` | brand, creator, admin | R: own deliverables (admin: all), 20 per page; brands see how many submissions wait for review |
| `GET /collaborations/<id>/deliverables` | both parties, admin | R: deliverables of one collaboration with revision rounds and snapshot count |
| `POST /collaborations/<id>/deliverables` | brand | C: `INSERT … SELECT` only for the owning brand, active collaboration, due date ≥ today |
| `GET /deliverables/<id>?rpage=&mpage=` | both parties, admin | R: deliverable, revision history (newest first) and metric snapshots (newest first), each list 20 per page |
| `POST /deliverables/<id>/edit` | brand | U: only while `pending`; new due date not in the past (an unchanged old date is kept) |
| `POST /deliverables/<id>/delete` | brand | D: only while `pending` (never submitted) |
| `POST /deliverables/<id>/submit` | creator | U: `pending`/`revision_requested` → `submitted`, content URL must be `http(s)://` |
| `POST /deliverables/<id>/approve` | brand | U: `submitted` → `approved` (final) |
| `POST /deliverables/<id>/revision` | brand | U + C in one transaction: `submitted` → `revision_requested` and a `revision_requests` row |
| `POST /deliverables/<id>/metrics` | creator | C: one cumulative snapshot (rules below) |
| `GET/POST /metrics/<id>/edit` | creator | U: correct the numbers of a snapshot |
| `POST /metrics/<id>/delete` | creator | D: delete a snapshot |
| `GET /reports/overdue-deliverables` | brand (admin: `?brand_id=`) | Q-07 |
| `GET /reports/top-creators?campaign_id=` | brand for own campaigns, admin | Q-06 |

## Business rules and edge cases

All write statements are guarded: the owner and the expected old state are in the `WHERE` clause. If
nothing matches, nothing changes and the page explains why (e.g. the creator submitted while the brand
was editing).

* Deliverables change only while the collaboration is `active`. A completed collaboration cannot get
  new deliverables (it would no longer have “all deliverables approved”, FR-10); a cancelled one is history.
* Due date: not in the past and at most two years ahead. When a pending deliverable is edited, its old
  (possibly past) due date may stay, so a title can be fixed on an overdue deliverable.
* Content links: only absolute `http://` / `https://` URLs without spaces, at most 500 characters.
  `javascript:`, `data:` or relative links are refused, and a link that is not a web URL (for example
  one inserted by hand) is shown as plain text, never as `href` (stored XSS).
* `approved` is final: neither a second approval, a revision request nor a resubmission changes it.
* Performance metrics (FR-14, Milestone 2 Table 13 and rule 5):
  * only for the creator's own approved deliverables; `measured_on` between the approval day and today;
  * one snapshot per day (a duplicate day is reported on the date field, not as a database error);
  * running totals never go down: each value must be ≥ the previous snapshot and ≤ the next one
    (checked on insert and on update);
  * snapshots can be corrected or deleted while the collaboration is active. After the brand
    completes it, the recorded numbers are final (they are part of the reported results), but newer
    snapshots can still be added because the content keeps collecting views;
  * writing a snapshot locks the deliverable row (`SELECT … FOR NO KEY UPDATE`), so two simultaneous
    snapshots for the same deliverable are checked one after the other.
* “Today” is `CURRENT_DATE` of the database session, which the app sets to Europe/Istanbul, so the
  overdue list and the date rules do not shift between 00:00 and 03:00.
* NFR-06: invalid input is shown again with the user's values and a message next to each wrong
  field; every list has at most 20 rows per page.

## Why `revision_requests` has only Create and Read

`revision_requests` is the history of the brand's review rounds (Milestone 2, Table 12): one row is
written in the same transaction that returns a submission (FR-12) and the rows are shown to both
parties. They are deliberately never updated or deleted by a user:

* editing or deleting a round would rewrite what the creator was actually asked to change, and the
  round count is reported in Q-07 and on the collaboration page;
* the rows are removed only together with their deliverable (`ON DELETE CASCADE`), and a deliverable
  can only be deleted while it is pending, i.e. before any round could exist.

A wrong request is corrected the normal way: the creator resubmits and the brand approves or asks
again, which adds a new round.

## Changes compared with Milestone 2 (for the “deviations” section of the final report)

No table or column changed. The following rules and query details were added or changed in
Milestone 3:

1. **Q-06 benchmark.** Milestone 2 compared each creator with the plain average of the creators'
   engagement rates. Q-06 now uses the campaign's own rate (total interactions / total views), the
   value Q-05 also shows; the campaign is filtered before the latest snapshots are read, and the
   result is paged. Reason and example: see “Complex queries” below.
2. **Metric snapshots are running totals that never go down.** Milestone 2 defined them as cumulative
   but did not enforce the order; now each value must be ≥ the previous snapshot and ≤ the next one,
   under a row lock on the deliverable.
3. **Metric snapshots are final after completion.** Correcting or deleting a snapshot is allowed while
   the collaboration is active; after the brand completes it only newer snapshots can be added.
4. **Due dates** of new or moved deliverables cannot lie in the past (Milestone 2 had no rule).
5. **Content links** must be absolute `http(s)` URLs (security, stored XSS).

## Complex queries

**Q-07 — overdue deliverables with revision rounds (FR-11, FR-12).** JOINs, `LEFT JOIN` + `COUNT`,
`GROUP BY`, date arithmetic, `COUNT(*) OVER ()` for the total, `LIMIT/OFFSET`. Lists deliverables of
active collaborations that are past their due date and still wait for the creator (`pending` or
`revision_requested`), most days overdue first. Work waiting for the brand's review (`submitted`) is
not overdue; the page shows how many submissions wait for review and links to them.

**Q-06 — creators above the campaign's engagement (FR-14, FR-15).** CTEs, correlated subquery (latest
snapshot of each approved deliverable, because snapshots are cumulative and never summed), nested
subquery in `WHERE` (campaign rate), `GROUP BY`, `NULLIF`, `COUNT(*) OVER ()`, `LIMIT/OFFSET`.
Changes since Milestone 3 started:
* The campaign is filtered first, so only that campaign's snapshots are read (before, the latest
  snapshot of every deliverable in the database was computed).
* The benchmark is the campaign's own rate, total interactions / total views over its measured creators,
  instead of the plain average of the creators' rates. With the plain average a creator with 300 views
  weighs as much as one with 300,000; the campaign rate is also exactly what Q-05 shows as the
  campaign's engagement, so the two reports agree. Example from the tests: rates 20 % (100 views),
  6 % and 4 % (10,000 views each) give a campaign rate of 5.07 %, so the first two creators are listed;
  the plain average (10 %) would have listed only the small one.
* With one measured creator nobody can be above the campaign's own rate; the page says so instead of
  showing an empty table.

Timing on the seeded database (PostgreSQL 16, scale 1): Q-06 for campaign 961 ≈ 6 ms, Q-07 for brand 21 ≈ 3 ms.

## Concurrency (“what if two people click at the same moment?”)

`db/tests/deliverables_concurrency_test.py` runs two transactions step by step:

1. Approve and request revision on the same submission, in both orders: the second request waits for
   the first one's row lock, then its guarded `UPDATE … WHERE status = 'submitted'` re-checks the new
   row version and changes nothing. No orphan revision row is left.
2. Two snapshots for different days of the same deliverable: without the lock (control) the stored
   series goes down (1000, 4000, 3000), which shows the race is real; with `add_metric` the second
   request waits for the lock, sees the first snapshot and is refused on the views field.

## How to run

```sh
# seeded development database
psql -d teamsql -v ON_ERROR_STOP=1 -f db/tests/deliverables_tests.sql
DATABASE_URL=postgresql://postgres:PASSWORD@localhost:5432/teamsql python db/tests/deliverables_crud_smoke.py
# dedicated test database created with schema.sql (its name must contain "test")
TEST_DATABASE_URL=postgresql://postgres:PASSWORD@localhost:5432/teamsql_test python db/tests/test_deliverables_flask.py
TEST_DATABASE_URL=postgresql://postgres:PASSWORD@localhost:5432/teamsql_test python db/tests/deliverables_concurrency_test.py
```
(PowerShell: `$env:DATABASE_URL = "..."` / `$env:TEST_DATABASE_URL = "..."` before the command.)

## Results — 11 December 2026

Environment: Linux x86-64, Python 3.13, PostgreSQL 16.15, Flask 3.1, psycopg 3.3; data from `seed.py`
(scale 1: 3,551 deliverables, 801 revision requests, 8,476 metric snapshots).

| Suite | Passed |
|---|---|
| Constraint tests (`deliverables_tests.sql`) | 17 / 17 |
| CRUD smoke checks | 32 / 32 |
| Flask tests | 22 / 22 |
| Concurrency checks | 12 / 12 |
| NFR-03 check of the whole repository (`nfr03_sql_parameters_check.py --live`) | passed |

The full browser flow was also run with the real login (brand2@example.com, creator8@example.com,
creator20@example.com): define with field errors → define → request revision → `javascript:` link
refused → resubmit → approve → metric that goes down refused → Q-07 → Q-06; a creator opening Q-07
and another brand opening the deliverable both get 403.

## Results — 17 December 2026 (Milestone 4)

Environment: macOS (arm64), Python 3.13, PostgreSQL 16.16, Flask 3.1, psycopg 3.3; a fresh database
created with `schema.sql` and filled with `seed.py` (3,551 deliverables, 801 revision requests,
8,443 metric snapshots). All suites pass again on the final `main`: constraint tests 17 / 17, CRUD
smoke checks 32 / 32, Flask tests 22 / 22, concurrency checks 12 / 12, NFR-03 check (`--live`) passed.

**Seed data fix (performance_metrics).** `seed.py` took the approval day of a deliverable from the UTC
timestamp, but the app (and FR-14) uses the Istanbul date. For approvals between 21:00 and 24:00 UTC
the first snapshot was one day before the approval day: 63 of 8,476 snapshots broke the rule
"measured_on between the approval day and today". `seed.py` now moves such a first snapshot to the
Istanbul approval day; when the next snapshot is already on that day, the later (higher) running
totals are kept, so 33 snapshots merge and 8,443 remain. The random calls are unchanged: the other
12 tables are identical row for row, and the latest snapshot of every deliverable (the one Q-05 and
Q-06 read) has the same values, so the reports show the same numbers. Check on the seeded database:

| Check | Violations |
|---|---|
| Snapshot lower than the previous snapshot | 0 |
| Snapshot outside approval day … today | 0 (before the fix: 63) |
| Snapshot of a deliverable that is not approved | 0 |
| Revision round of a never-submitted deliverable | 0 |

## Merge history (PR #2)

The SQL part of `feature/deliverables-flask-setup` (320bb52) was merged into `main` on 10 December.
Its second commit (8d6a776, a separate Flask skeleton in an `app/` package with `run.py`) conflicted
with the shared skeleton and was merged later with the conflicts resolved: the `app/` package,
`app/db.py` and `run.py` were not taken over (an `app/` package shadows `app.py`, it used a second
transaction model, and its routes took `brand_id` from the URL), and `db/__init__.py` /
`db/queries/__init__.py` stay deleted (a `db/` package shadows `db.py`). The Q-06 / Q-07 pages of that
commit now live in `routes/deliverables.py`, with the brand taken from the session.
