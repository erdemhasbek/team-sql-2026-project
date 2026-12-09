"""NFR-04: 20 filtered SQL searches on a dedicated seeded PostgreSQL database."""
import os
import time
import platform
from pathlib import Path
import psycopg

BENCHMARK_DATABASE_URL = os.environ.get(
    'BENCHMARK_DATABASE_URL', 'postgresql:///teamsql_ceren_benchmark'
)
SQL = (Path(__file__).resolve().parents[1] / 'queries' / 'campaign_search.sql').read_text()

def main():
    with psycopg.connect(BENCHMARK_DATABASE_URL) as conn:
        database_name = conn.execute('SELECT current_database()').fetchone()[0]
        if 'benchmark' not in database_name.lower():
            raise SystemExit('Refusing to benchmark a database not named for benchmarking.')
        count = conn.execute('SELECT count(*) FROM campaigns').fetchone()[0]
        if count != 10000:
            raise SystemExit(f'Expected exactly 10000 campaigns, got {count}')
        niches = [r[0] for r in conn.execute('SELECT niche_id FROM niches ORDER BY niche_id').fetchall()]
        if not niches:
            raise SystemExit('The benchmark database must contain seeded niches.')
        print(platform.platform(), platform.python_version(), conn.info.server_version, 'campaigns:', count)
        times = []
        failures = []
        for i in range(20):
            params = dict(niche_id=niches[i % len(niches)] if i % 4 else None,
                          min_budget=5000 + i * 250, max_budget=50000,
                          start_from='2026-01-01', end_to=None, keyword=None, offset=(i % 3)*20)
            start = time.perf_counter()
            rows = conn.execute(SQL, params).fetchall()
            elapsed = time.perf_counter() - start
            times.append(elapsed)
            valid = bool(rows)
            if not valid:
                failures.append(i + 1)
            print(f'{i+1:02d}: {"PASS" if valid else "FAIL"} | {elapsed:.4f}s | {len(rows)} rows')
        passed = sum(t <= 1 for t in times)
        print(f'{passed}/20 within 1 second; database-driver timing (includes fetch, excludes Flask).')
        valid = len(times) == 20 and not failures and passed >= 19
        print('Preliminary SQL benchmark:', 'PASS' if valid else 'FAIL')
        return 0 if valid else 1

if __name__ == '__main__':
    raise SystemExit(main())
