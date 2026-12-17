"""Populate the TeamSQL database with realistic, rule-consistent sample data (Milestone 3).

Every row obeys the Milestone 2 rules, so all team members can test their own features
on the same data set. A fixed random seed makes the data identical on every run.

Usage (PowerShell):
    pip install faker "psycopg[binary]" bcrypt
    $env:DATABASE_URL = "postgresql://postgres:PASSWORD@localhost:5432/teamsql"
    python db/seed.py                 # database must be empty (schema.sql already run)
    python db/seed.py --reset         # delete ALL rows first, then reload
    python db/seed.py --scale 10      # 10x data (10,000 campaigns) for the NFR-04 performance test

Test accounts (password for every seeded user: Test1234!):
    admin1@teamsql.com ... admin5@teamsql.com
    brand1@example.com ... ; creator1@example.com ...
"""
import argparse
import math
import os
import random
import sys
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import bcrypt
import psycopg
from faker import Faker

SEED = 42
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)   # fixed "today" so the data is reproducible
APP_TZ = ZoneInfo("Europe/Istanbul")                         # the app's time zone (APP_TIMEZONE in app.py)
TEST_PASSWORD = "Test1234!"

NICHES = ["fitness", "food", "beauty", "gaming", "travel", "tech", "fashion", "music",
          "education", "lifestyle", "sports", "finance", "parenting", "automotive", "art"]
INDUSTRIES = ["Sports", "Food & Beverage", "Beauty", "Technology", "Fashion", "Travel",
              "Gaming", "Education", "Finance", "Automotive"]
PLATFORMS = ["instagram", "youtube", "tiktok", "twitch", "x", "other"]
PLATFORM_WEIGHTS = [30, 25, 25, 8, 7, 5]

ALL_TABLES = ("performance_metrics, revision_requests, deliverables, payments, collaborations, "
              "invitations, applications, campaigns, creator_niches, creators, niches, brands, users")


def money(cents: int) -> Decimal:
    return Decimal(cents) / 100


def rand_time(rng, start, end):
    """Random moment in [start, end]."""
    if end <= start:
        return start
    return start + (end - start) * rng.random()


def weighted(rng, pairs):
    return rng.choices([p[0] for p in pairs], weights=[p[1] for p in pairs])[0]


def build(scale: int, password_hash: str):
    rng = random.Random(SEED)
    Faker.seed(SEED)
    fake = Faker(["en_US", "tr_TR"])

    n_admin, n_brand, n_creator, n_campaign = 5, 100 * scale, 500 * scale, 1000 * scale
    D = {}   # table name -> list of row tuples

    # ---------- niches, users, profiles ----------
    D["niches"] = [(i + 1, name) for i, name in enumerate(NICHES)]
    niche_ids = [r[0] for r in D["niches"]]

    users, brands, creators = [], [], []
    uid = 0

    def add_user(email, role):
        nonlocal uid
        uid += 1
        status = "suspended" if role != "admin" and rng.random() < 0.03 else "active"
        created = rand_time(rng, datetime(2025, 10, 1, tzinfo=timezone.utc), datetime(2026, 1, 5, tzinfo=timezone.utc))
        users.append((uid, email, password_hash, role, status, created))
        return uid

    for i in range(1, n_admin + 1):
        add_user(f"admin{i}@teamsql.com", "admin")
    brand_ids, creator_ids = [], []
    for i in range(1, n_brand + 1):
        b = add_user(f"brand{i}@example.com", "brand")
        brand_ids.append(b)
        brands.append((b, "brand", fake.company()[:150], rng.choice(INDUSTRIES),
                       f"https://{fake.domain_word()}.example.com", fake.paragraph(2)))
    follower = {}
    for i in range(1, n_creator + 1):
        c = add_user(f"creator{i}@example.com", "creator")
        creator_ids.append(c)
        follower[c] = int(min(rng.lognormvariate(math.log(8000), 1.6), 20_000_000))
        creators.append((c, "creator", fake.name()[:100], fake.sentence(), weighted(rng, list(zip(PLATFORMS, PLATFORM_WEIGHTS))), follower[c]))
    D["users"], D["brands"], D["creators"] = users, brands, creators

    creator_niche = []
    niche_creators = {n: [] for n in niche_ids}
    for c in creator_ids:
        for n in rng.sample(niche_ids, rng.choice([1, 2, 2, 3])):
            creator_niche.append((c, n))
            niche_creators[n].append(c)
    D["creator_niches"] = creator_niche

    # ---------- campaigns ----------
    campaigns, camp = [], {}
    for cid in range(1, n_campaign + 1):
        is_open = rng.random() < 0.70
        lo, hi = ((datetime(2026, 8, 1, tzinfo=timezone.utc), datetime(2026, 11, 15, tzinfo=timezone.utc)) if is_open
                  else (datetime(2026, 1, 10, tzinfo=timezone.utc), datetime(2026, 10, 15, tzinfo=timezone.utc)))
        created = rand_time(rng, lo, hi)
        start = created.date() + timedelta(days=rng.randint(5, 60))
        end = start + timedelta(days=rng.randint(30, 120))
        budget = rng.randint(10, 120) * 500
        row = (cid, rng.choice(brand_ids), rng.choice(niche_ids), fake.catch_phrase()[:150], fake.paragraph(2),
               money(budget * 100), start, end, "open" if is_open else "closed", created)
        campaigns.append(row)
        camp[cid] = {"budget": budget, "open": is_open, "created": created, "start": start, "end": end,
                     "niche": row[2], "committed": 0}
    D["campaigns"] = campaigns

    # ---------- applications and invitations ----------
    def pick_creators(cid, k, taken):
        out = []
        pool = niche_creators[camp[cid]["niche"]]
        for _ in range(k):
            for _try in range(6):
                c = rng.choice(pool) if (pool and rng.random() < 0.7) else rng.choice(creator_ids)
                if c not in taken:
                    taken.add(c)
                    out.append(c)
                    break
        return out

    def fee(cid):
        return rng.randint(6, min(120, max(6, camp[cid]["budget"] // 100))) * 50

    def request_times(cid):
        created = min(camp[cid]["created"] + timedelta(days=rng.uniform(1, 25)), NOW - timedelta(days=10))
        return created, created + timedelta(hours=rng.uniform(2, 72))

    apps, invs = [], []
    app_pair, inv_pair = {}, {}
    sources = []   # accepted requests: (kind, id, campaign, creator, fee, resolved_at)

    def try_accept(cid, f):
        if camp[cid]["committed"] + f <= camp[cid]["budget"]:
            camp[cid]["committed"] += f
            return True
        return False

    for cid in range(1, n_campaign + 1):
        taken = set()
        for c in pick_creators(cid, rng.randint(0, 12), taken):
            f = fee(cid)
            created, resolved = request_times(cid)
            if camp[cid]["open"]:
                st = weighted(rng, [("pending", 45), ("accepted", 14), ("rejected", 24), ("withdrawn", 17)])
            else:
                st = weighted(rng, [("cancelled", 40), ("accepted", 15), ("rejected", 25), ("withdrawn", 20)])
            if st == "accepted" and not try_accept(cid, f):
                st = "rejected"
            aid = len(apps) + 1
            apps.append([aid, cid, c, money(f * 100), fake.sentence() if rng.random() < 0.7 else None,
                         st, created, None if st == "pending" else resolved])
            app_pair[(cid, c)] = aid
            if st == "accepted":
                sources.append(("application", aid, cid, c, f, resolved))
        for c in pick_creators(cid, rng.randint(0, 6), taken):
            f = fee(cid)
            created, resolved = request_times(cid)
            if camp[cid]["open"]:
                st = weighted(rng, [("pending", 45), ("accepted", 30), ("declined", 25)])
            else:
                st = weighted(rng, [("cancelled", 40), ("accepted", 25), ("declined", 35)])
            if st == "accepted" and not try_accept(cid, f):
                st = "declined"
            iid = len(invs) + 1
            invs.append([iid, cid, c, money(f * 100), fake.sentence() if rng.random() < 0.7 else None,
                         st, created, None if st == "pending" else resolved])
            inv_pair[(cid, c)] = iid
            if st == "accepted":
                sources.append(("invitation", iid, cid, c, f, resolved))

    # Test scenarios: the same creator has both an application and an invitation for one campaign.
    accepted_apps = [a for a in apps if a[5] == "accepted" and (a[1], a[2]) not in inv_pair]
    for a in rng.sample(accepted_apps, min(25 * scale, len(accepted_apps))):      # accepted app, invitation auto-cancelled
        iid = len(invs) + 1
        invs.append([iid, a[1], a[2], a[3], "Invitation superseded by the accepted application", "cancelled", a[6], a[7]])
        inv_pair[(a[1], a[2])] = iid
    accepted_invs = [i for i in invs if i[5] == "accepted" and (i[1], i[2]) not in app_pair]
    for i in rng.sample(accepted_invs, min(25 * scale, len(accepted_invs))):      # accepted invitation, application auto-cancelled
        aid = len(apps) + 1
        apps.append([aid, i[1], i[2], i[3], "Application superseded by the accepted invitation", "cancelled", i[6], i[7]])
        app_pair[(i[1], i[2])] = aid
    pending_apps = [a for a in apps if a[5] == "pending" and (a[1], a[2]) not in inv_pair]
    for a in rng.sample(pending_apps, min(15 * scale, len(pending_apps))):       # both still pending
        iid = len(invs) + 1
        invs.append([iid, a[1], a[2], a[3], "Please consider this offer", "pending",
                     a[6] + timedelta(hours=1), None])
        inv_pair[(a[1], a[2])] = iid
    D["applications"] = [tuple(a) for a in apps]
    D["invitations"] = [tuple(i) for i in invs]

    # ---------- collaborations, deliverables, revisions, payments, metrics ----------
    collabs, delivs, revs, pays, metrics = [], [], [], [], []
    for n, (kind, sid, cid, c, f, resolved) in enumerate(sources, start=1):
        t0 = resolved
        status = weighted(rng, [("active", 55), ("completed", 30), ("cancelled", 15)])
        cinfo = camp[cid]
        ended = None
        dl = []   # (status, due, submitted_at, approved_at)

        def due():
            return cinfo["start"] + timedelta(days=rng.randint(0, (cinfo["end"] - cinfo["start"]).days))

        if status == "cancelled":
            ended = rand_time(rng, t0 + timedelta(hours=1), NOW)
            for _ in range(rng.choice([0, 0, 1, 2])):
                st = rng.choice(["pending", "submitted", "revision_requested"])
                sub = None if st == "pending" else rand_time(rng, t0, ended)
                dl.append((st, due(), sub, None))
        else:
            k = rng.randint(1, 4)
            sts = ["approved"] * k if status == "completed" else \
                  [weighted(rng, [("pending", 30), ("submitted", 25), ("revision_requested", 15), ("approved", 30)]) for _ in range(k)]
            if status == "active" and all(s == "approved" for s in sts):
                sts[-1] = "submitted"
            for st in sts:
                sub = appr = None
                if st != "pending":
                    sub = rand_time(rng, t0 + timedelta(hours=1), NOW - timedelta(days=2))
                if st == "approved":
                    appr = min(sub + timedelta(hours=rng.uniform(2, 120)), NOW)
                dl.append((st, due(), sub, appr))
            if status == "completed":
                ended = min(max(d[3] for d in dl) + timedelta(hours=rng.uniform(1, 48)), NOW)

        collabs.append((n, cid, c, sid if kind == "application" else None, sid if kind == "invitation" else None,
                        money(f * 100), status, t0, ended))

        for j, (st, dd, sub, appr) in enumerate(dl, start=1):
            did = len(delivs) + 1
            delivs.append((did, n, f"Deliverable {j}: {fake.bs()[:100]}", fake.sentence(), dd,
                           None if st == "pending" else f"https://social.example.com/post/{fake.uuid4()}",
                           st, sub, appr))
            rounds = 0
            if st == "revision_requested":
                rounds = rng.choice([1, 1, 1, 2])
            elif st in ("submitted", "approved"):
                rounds = rng.choice([0, 0, 0, 0, 0, 0, 1])
            for r in range(rounds):
                if st == "revision_requested" and r == rounds - 1:
                    req = min(sub + timedelta(hours=rng.uniform(1, 48)), NOW)
                else:
                    req = rand_time(rng, t0, sub)
                revs.append((len(revs) + 1, did, fake.sentence(nb_words=12), req))
            if st == "approved":                                   # cumulative daily snapshots (FR-14)
                d0, today = appr.date(), NOW.date()
                days = (today - d0).days
                if days >= 0:
                    picks = sorted(rng.sample(range(days + 1), min(rng.randint(2, 8), days + 1)))
                    views = max(200, int(follower[c] * rng.uniform(0.02, 0.3)))
                    lr, cr, kr = rng.uniform(0.02, 0.10), rng.uniform(0.002, 0.01), rng.uniform(0.005, 0.03)
                    # The app's approval day is the Istanbul date of approved_at (FR-14: measured_on lies
                    # between that day and today). An approval between 21:00 and 24:00 UTC falls on the next
                    # Istanbul day, so the first snapshot is moved to that day; if the next snapshot is already
                    # there, the later (higher) running totals are kept. The random calls stay the same, so
                    # every other table of the seed data is unchanged.
                    first_day = appr.astimezone(APP_TZ).date()
                    series = []
                    for off in picks:
                        views += int(views * rng.uniform(0.05, 0.4))
                        day = max(d0 + timedelta(days=off), first_day)
                        snapshot = (day, views, int(views * lr), int(views * cr), int(views * kr))
                        if series and series[-1][0] == day:
                            series[-1] = snapshot
                        else:
                            series.append(snapshot)
                    for day, v, lk, cm, ck in series:
                        metrics.append((len(metrics) + 1, did, day, v, lk, cm, ck,
                                        datetime.combine(day, time(18, 0), tzinfo=timezone.utc)))

        # payments: paid + pending (+ failed) never exceed the agreed fee (FR-13)
        horizon = ended or NOW
        n_pay = rng.choice([1, 2, 3]) if status == "cancelled" else rng.choice([0, 1, 1, 2, 2, 3])
        total, left = f * 100, f * 100
        for p in range(n_pay):
            amt = max(100, int(total * rng.uniform(0.15, 0.5)) // 100 * 100)
            if amt > left:
                break
            left -= amt
            if status == "cancelled":
                st = weighted(rng, [("paid", 40), ("failed", 60)])      # no pending payments on a cancelled deal
            elif status == "completed":
                st = weighted(rng, [("paid", 70), ("pending", 20), ("failed", 10)])
            else:
                st = weighted(rng, [("paid", 50), ("pending", 40), ("failed", 10)])
            rec = rand_time(rng, t0, horizon)
            paid_at = min(rec + timedelta(hours=rng.uniform(1, 240)), horizon) if st == "paid" else None
            pays.append((len(pays) + 1, n, money(amt), st, fake.sentence(nb_words=4) if rng.random() < 0.3 else None,
                         rec, paid_at))

    D["collaborations"], D["deliverables"], D["revision_requests"] = collabs, delivs, revs
    D["payments"], D["performance_metrics"] = pays, metrics
    return D


INSERTS = [
    ("niches", "niche_id, name"),
    ("users", "user_id, email, password_hash, role, status, created_at"),
    ("brands", "brand_id, role, company_name, industry, website, description"),
    ("creators", "creator_id, role, display_name, bio, main_platform, follower_count"),
    ("creator_niches", "creator_id, niche_id"),
    ("campaigns", "campaign_id, brand_id, niche_id, title, requirements, budget, start_date, end_date, status, created_at"),
    ("applications", "application_id, campaign_id, creator_id, proposed_fee, cover_note, status, created_at, resolved_at"),
    ("invitations", "invitation_id, campaign_id, creator_id, offered_fee, message, status, created_at, resolved_at"),
    ("collaborations", "collaboration_id, campaign_id, creator_id, application_id, invitation_id, agreed_fee, status, created_at, ended_at"),
    ("deliverables", "deliverable_id, collaboration_id, title, description, due_date, content_url, status, submitted_at, approved_at"),
    ("revision_requests", "revision_request_id, deliverable_id, feedback, requested_at"),
    ("payments", "payment_id, collaboration_id, amount, status, note, recorded_at, paid_at"),
    ("performance_metrics", "performance_metric_id, deliverable_id, measured_on, views, likes, comments, clicks, recorded_at"),
]
SERIAL_PK = {"niches": "niche_id", "users": "user_id", "campaigns": "campaign_id", "applications": "application_id",
             "invitations": "invitation_id", "collaborations": "collaboration_id", "deliverables": "deliverable_id",
             "revision_requests": "revision_request_id", "payments": "payment_id",
             "performance_metrics": "performance_metric_id"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true", help="delete ALL existing rows before loading")
    ap.add_argument("--scale", type=int, default=1, help="data size multiplier (10 = 10,000 campaigns)")
    args = ap.parse_args()
    url = os.environ.get("DATABASE_URL")
    if not url:
        sys.exit("Set the DATABASE_URL environment variable first.")

    password_hash = bcrypt.hashpw(TEST_PASSWORD.encode(), bcrypt.gensalt()).decode()
    data = build(args.scale, password_hash)

    with psycopg.connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM users")
            if cur.fetchone()[0] > 0:
                if not args.reset:
                    sys.exit("Database already has data. Use --reset to delete it and reload.")
                cur.execute(f"TRUNCATE {ALL_TABLES} RESTART IDENTITY CASCADE")
            for table, cols in INSERTS:                      # foreign-key order
                marks = ", ".join(["%s"] * (cols.count(",") + 1))
                cur.executemany(f"INSERT INTO {table} ({cols}) VALUES ({marks})", data[table])
            for table, pk in SERIAL_PK.items():              # rows were inserted with explicit ids
                cur.execute(f"SELECT setval(pg_get_serial_sequence('{table}', '{pk}'), (SELECT max({pk}) FROM {table}))")
        conn.commit()
    for table, _ in INSERTS:
        print(f"{table:22s} {len(data[table]):>7d} rows")
    print(f"\nAll seeded users have the password: {TEST_PASSWORD}")


if __name__ == "__main__":
    main()
