"""NFR-04: 20 filtered searches on a separate seeded PostgreSQL database."""
import os
import time
import platform
from pathlib import Path
import psycopg

SQL = (Path(__file__).resolve().parents[1] / 'queries' / 'campaign_search.sql').read_text()

def main():
    with psycopg.connect(os.environ['DATABASE_URL']) as conn:
        count = conn.execute('SELECT count(*) FROM campaigns').fetchone()[0]
        if count != 10000:
            raise SystemExit(f'Expected exactly 10000 campaigns, got {count}')
        niches = [r[0] for r in conn.execute('SELECT niche_id FROM niches ORDER BY niche_id').fetchall()]
        print(platform.platform(), platform.python_version(), conn.info.server_version, 'campaigns:', count)
        times = []
        for i in range(20):
            params = dict(niche_id=niches[i % len(niches)] if i % 4 else None,
                          min_budget=5000 + i * 250, max_budget=50000,
                          start_from='2026-01-01', end_to=None, keyword=None, offset=(i % 3)*20)
            start = time.perf_counter()
            rows = conn.execute(SQL, params).fetchall()
            elapsed = time.perf_counter() - start
            times.append(elapsed)
            print(f'{i+1:02d}: {elapsed:.4f}s | {len(rows)} rows')
        passed = sum(t <= 1 for t in times)
        print(f'{passed}/20 within 1 second; database-driver timing (includes fetch, excludes Flask).')
        print('Preliminary SQL benchmark:', 'PASS' if passed >= 19 else 'FAIL')
        return 0 if passed >= 19 else 1

if __name__ == '__main__':
    raise SystemExit(main())
