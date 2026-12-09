"""NFR-04: benchmark 20 real campaign-search requests against a dedicated PostgreSQL database."""
import importlib
import os
import platform
import sys
import time
from pathlib import Path
from urllib.parse import urlencode

import psycopg
from markupsafe import escape
from psycopg.rows import dict_row

BENCHMARK_DATABASE_URL = os.environ.get(
    "BENCHMARK_DATABASE_URL", "postgresql:///teamsql_ceren_benchmark"
)
os.environ["DATABASE_URL"] = BENCHMARK_DATABASE_URL
os.environ.setdefault("SECRET_KEY", "creator-campaign-benchmark-secret")
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app import create_app


def build_requests(rows):
    requests = []
    for index, row in enumerate(rows):
        params = {"keyword": row["title"]}
        mode = index % 5
        if mode in (0, 4):
            params["niche_id"] = str(row["niche_id"])
        if mode in (1, 4):
            params["min_budget"] = str(row["budget"])
            params["max_budget"] = str(row["budget"])
        if mode in (2, 4):
            params["start_from"] = row["start_date"].isoformat()
            params["end_to"] = row["end_date"].isoformat()
        requests.append((params, row["title"]))
    if len({tuple(sorted(params.items())) for params, _ in requests}) != 20:
        raise RuntimeError("The benchmark must generate 20 distinct filter combinations.")
    return requests


def main():
    with psycopg.connect(BENCHMARK_DATABASE_URL, row_factory=dict_row) as conn:
        database_name = conn.execute(
            "SELECT current_database() AS name"
        ).fetchone()["name"]
        if "benchmark" not in database_name.lower():
            raise SystemExit("Refusing to benchmark a database not named for benchmarking.")
        count = conn.execute("SELECT count(*) AS total FROM campaigns").fetchone()["total"]
        if count != 10_000:
            raise SystemExit(
                f"Expected exactly 10000 campaigns in the dedicated benchmark database, got {count}. "
                "Initialize an empty benchmark database with schema.sql and `python db/seed.py --scale 10`."
            )
        rows = conn.execute(
            """SELECT DISTINCT ON (c.title)
                      c.title, c.niche_id, c.budget, c.start_date, c.end_date
               FROM campaigns c
               JOIN brands b ON b.brand_id = c.brand_id
               JOIN users u ON u.user_id = b.brand_id
               WHERE c.status = 'open' AND u.status = 'active'
                 AND c.title !~ '[%_]'
               ORDER BY c.title, c.campaign_id
               LIMIT 20"""
        ).fetchall()
        postgres_version = conn.info.server_version
    if len(rows) < 20:
        raise SystemExit(f"Expected 20 distinct active open campaign fixtures, found {len(rows)}.")
    requests = build_requests(rows)

    app = create_app()
    app.config.update(TESTING=True)
    route_module = importlib.import_module("routes.creator_campaigns")
    original_search = route_module.repo.search_campaigns
    sql_times = []
    sql_results = []

    def measured_search(*args, **kwargs):
        started = time.perf_counter()
        results = original_search(*args, **kwargs)
        sql_times.append(time.perf_counter() - started)
        sql_results.append(results)
        return results

    route_module.repo.search_campaigns = measured_search
    http_times = []
    failures = []
    try:
        client = app.test_client()
        for index, (params, expected_title) in enumerate(requests, start=1):
            request_sql_count = len(sql_results)
            started = time.perf_counter()
            response = client.get("/campaigns?" + urlencode(params))
            elapsed = time.perf_counter() - started
            http_times.append(elapsed)
            search_calls = len(sql_results) - request_sql_count
            result_rows = sql_results[-1] if search_calls == 1 else []

            valid = response.status_code == 200 and search_calls == 1 and bool(result_rows)
            if expected_title not in {row["title"] for row in result_rows}:
                valid = False
            if valid:
                expected_row = next(row for row in result_rows if row["title"] == expected_title)
                expected_html_title = str(escape(expected_row["title"])).encode()
                expected_count = (
                    f'<td class="num">{expected_row["application_count"]}</td>'.encode()
                )
                valid = expected_html_title in response.data and expected_count in response.data
            if not valid:
                failures.append(index)
            status = "PASS" if valid else "FAIL"
            sql_elapsed = sql_times[-1] if len(sql_times) > request_sql_count else float("nan")
            print(
                f"{index:02d}: {status} | SQL+fetch {sql_elapsed:.4f}s | "
                f"Flask HTTP+render {elapsed:.4f}s | HTTP {response.status_code} | "
                f"{len(result_rows)} rows"
            )
    finally:
        route_module.repo.search_campaigns = original_search

    within_limit = sum(elapsed <= 1 for elapsed in http_times)
    print(platform.platform(), platform.python_version(), f"PostgreSQL {postgres_version}")
    print(
        f"SQL search+fetch average/max: {sum(sql_times) / len(sql_times):.4f}s / "
        f"{max(sql_times):.4f}s"
    )
    print(
        f"Flask HTTP+template average/max: {sum(http_times) / len(http_times):.4f}s / "
        f"{max(http_times):.4f}s"
    )
    print(f"{within_limit}/20 HTTP requests within 1 second")
    passed = len(http_times) == 20 and not failures and within_limit >= 19
    print("NFR-04 HTTP benchmark:", "PASS" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
