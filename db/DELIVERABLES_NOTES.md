# Deliverables, revisions and performance metrics — Milestone 3 progress

Owner: Alperen Sağlam · FR-11, FR-12, FR-14, NFR-06, NFR-07 · tables `deliverables`, `revision_requests`, `performance_metrics` · queries Q-06, Q-07.
The schema is unchanged from Milestone 2.

## What is implemented

| File | Content |
|---|---|
| `db/queries/deliverables_repository.py` | Raw SQL CRUD for the three tables. Ownership and state rules are part of each statement's `WHERE` clause (guarded updates), all values are bound parameters. |
| `db/queries/overdue_deliverables.sql` | Q-07: a brand's overdue deliverables with revision rounds |
| `db/queries/above_average_engagement.sql` | Q-06: creators above the campaign's average engagement rate (latest snapshot per deliverable, nested subquery for the average) |
| `db/tests/deliverables_tests.sql` | 17 constraint tests, all fixture rows rolled back |
| `db/tests/deliverables_crud_smoke.py` | 22 checks that call every repository function on the seeded data, then roll back |
| `app/routes/deliverables.py` | Flask routes that run Q-06 and Q-07 |

CRUD coverage:

| Operation | Function | Rule enforced in SQL |
|---|---|---|
| C deliverable | `create_deliverable` | only the owning brand, only on an active collaboration |
| R deliverables | `list_deliverables` | only the brand or the creator of the collaboration; 20 per page (NFR-06) |
| U deliverable | `update_deliverable` | only while `pending` |
| D deliverable | `delete_deliverable` | only while `pending` (never submitted); revision rows cascade |
| U submit / resubmit | `submit_deliverable` | `pending` or `revision_requested` → `submitted`, creator only |
| U approve | `approve_deliverable` | `submitted` → `approved`, brand only; final |
| U + C request revision | `request_revision` | status change and `revision_requests` row in one transaction |
| R revisions | `list_revisions` | brand or creator |
| C / R / U / D metrics | `add_metric`, `list_metrics`, `update_metric`, `delete_metric` | own approved deliverables only, `measured_on` between approval date and today, one row per day |

## How to run

```sh
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/tests/deliverables_tests.sql
python db/tests/deliverables_crud_smoke.py
```

## Results — 2 December 2026

Environment: macOS (ARM64), Python 3.13, PostgreSQL 14, data from `seed.py` (scale 1: 3,551 deliverables, 801 revision requests, 8,476 metric snapshots).

| Suite | Passed |
|---|---|
| Constraint tests | 17 / 17 |
| CRUD smoke checks | 22 / 22 |
| Flask routes (`/`, `/health`, Q-06, Q-07) | 4 / 4 return 200 |

Sample output: brand 21 has 20 overdue deliverables (Q-07); campaign 961 of brand 7 has 2 creators above the average engagement (Q-06). The same campaign requested with another brand id returns no rows.

## Remaining work for Milestone 3

1. Forms and routes for the brand (define / edit / delete deliverable, approve, request revision) and for the creator (submit, enter metrics), using the repository functions above.
2. Take `brand_id` / `creator_id` from the session once login (FR-01) is merged, and return 403 for other users (NFR-02).
3. Required-field validation with a message next to the wrong field, and pagination links on list pages (NFR-06).
4. Show Q-06 inside the campaign report page together with Q-05 (FR-15, with Emir Selim İslam).
