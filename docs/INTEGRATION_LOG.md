# Integration log

Record of merges into `main`, so every member can see what was integrated, from where, and what is still open.

---

## 10 December 2026 — collecting existing work into `main` (before Milestone 3)

Merged by: Erdem Hasbek (team leader)

### Starting point

| Branch | State before the merge |
|---|---|
| `main` (`b86e882`) | Shared Flask skeleton, collaborations/payments (Emir), creators/campaigns (Ceren), applications/invitations SQL and Q-04 (Erdem) |
| `derya-users-brands` (`056c646`) | One new file: raw SQL CRUD for users, brands, niches. No pull request. |
| `feature/deliverables-flask-setup` (`8d6a776`) | Two commits by Alperen: `320bb52` (SQL work) and `8d6a776` (a separate Flask skeleton). PR #2 had conflicts with `main`. |

### What was merged

| Merge commit | Source | Files added to `main` |
|---|---|---|
| `25ca555` | `derya-users-brands` (Derya Karadeniz) | `db/crud/users_brands_niches_crud.sql` |
| `55502f1` | commit `320bb52` of `feature/deliverables-flask-setup` (Alperen Sağlam) | `db/queries/deliverables_repository.py`, `db/queries/above_average_engagement.sql` (Q-06), `db/queries/overdue_deliverables.sql` (Q-07), `db/tests/deliverables_tests.sql`, `db/tests/deliverables_crud_smoke.py`, `db/DELIVERABLES_NOTES.md` |

Both are real merges (`--no-ff`), so the original commits keep their authors and hashes, and each member's contribution stays visible in the history.

### What was deliberately left out, and why

1. **`db/__init__.py` and `db/queries/__init__.py`** (empty files from `320bb52`).
   In Python a package directory takes precedence over a module with the same name. With `db/__init__.py` present, `import db` loads the empty `db/` package instead of the shared `db.py`, so `from db import query_one` fails in `security.py` and in every route module, and the app does not start.
   The smoke test does not need these files: it imports the repository through its file path.

2. **Commit `8d6a776`** (the separate Flask skeleton: `app/` package, `app/db.py`, `run.py`, `app/templates/`).
   It conflicts with the shared skeleton on `main` (`app.py`, `db.py`, `security.py`, `routes/`):
   - an `app/` package would shadow `app.py` (`flask --app app` and `from app import create_app` would load the wrong app);
   - it uses a different transaction model (commit at the end of each request instead of autocommit plus `with transaction():`);
   - its routes take `brand_id` from the URL instead of the logged-in user, so any visitor could open any brand's reports (NFR-02).

   This part stays on `feature/deliverables-flask-setup` and will be ported by its owner (see below).

### Check after the merge

- `import app` succeeds; `db` resolves to `db.py`.
- Blueprints registered: `main`, `collaborations`, `creator_campaigns` (23 routes).
- `db/queries/deliverables_repository.py` and `db/tests/deliverables_crud_smoke.py` compile.
- The SQL tests and queries were not executed during this merge (no database on the merging machine); run them on a seeded database as described in `db/DELIVERABLES_NOTES.md`.

### Still open

| Item | Owner | What to do |
|---|---|---|
| PR #3 (`main` → `feature/deliverables-flask-setup`) | Alperen | Opened in the wrong direction and no longer needed; close it. |
| PR #2 / deliverables Flask part | Alperen | Merge the current `main` into the branch, delete `app/`, `run.py`, `db/__init__.py`, `db/queries/__init__.py`, then add `routes/deliverables.py` using `db.py` helpers, `role_required` and `g.user` instead of a URL `brand_id`. Add `"deliverables"` to `MODULES` in `routes/__init__.py`. |
| Login, brand profiles, admin, Q-01 | Derya | `routes/auth.py`, `routes/brands.py`, `routes/admin.py`; until `auth` exists, no protected page can be reached. |
| Applications and invitations routes, Q-04 page | Erdem | `routes/matching.py`, using `create_from_application()` / `create_from_invitation()` from `routes/collaborations.py` inside one transaction (NFR-05). |
| Merged branches | — | `feature/creator-campaigns` and `feature/creator-campaigns-flask` are fully in `main` and can be deleted. |

### How to update your local copy

```sh
git checkout main
git pull origin main
```

If you work on a feature branch, bring it up to date with `git merge origin/main` before opening or updating a pull request.
