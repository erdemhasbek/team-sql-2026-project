"""NFR-03 check for the whole repository (owner: Emir Selim İslam).

NFR-03: "Every SQL statement containing user-supplied values uses bound parameters; no string
concatenation for values."

Part 1 (static, no database): reads every .py file of the repository and finds every call of
execute / executemany / query_all / query_one. The SQL argument must be
  * a string literal, or a module-level string constant,
  * an f-string whose {...} parts are only module-level string constants (fixed SQL fragments),
  * the text of a .sql file of the repository, or
  * the sql parameter of a helper that passes it on (db.py, test helpers).
Anything else is listed. Statements that build SQL from fixed identifiers (seed.py table names)
are in REVIEWED with the reason; an unreviewed finding makes the check fail.

Part 2 (needs the test database, like the Flask tests): sends SQL-injection strings to filters and
forms of the running app and checks that they are treated as plain values.

Run:
    python db/tests/nfr03_sql_parameters_check.py                 (part 1 only)
    $env:TEST_DATABASE_URL = "postgresql://postgres:PASSWORD@localhost:5432/teamsql_emir_test"
    python db/tests/nfr03_sql_parameters_check.py --live          (parts 1 and 2)
"""
import ast
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SQL_CALLS = {"execute", "executemany", "query_all", "query_one"}
PASS_THROUGH = {"sql", "query", "stmt"}           # parameter names of helper functions that forward SQL

# Reviewed statements that insert identifiers (never user values) into SQL text.
REVIEWED = {
    ("seed.py", "TRUNCATE {ALL_TABLES}"): "ALL_TABLES is a constant list of the 13 table names",
    ("seed.py", "INSERT INTO {table} ({cols})"): "table/cols come from the constant INSERTS list; values are %s parameters",
    ("seed.py", "SELECT setval(pg_get_serial_sequence"): "table/pk come from the constant SERIAL_PK dict",
}


def module_string_constants(tree):
    names = set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            value = node.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                names.add(node.targets[0].id)
            elif (isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute)
                  and value.func.attr == "read_text" and ".sql" in ast.unparse(value.func.value)):
                names.add(node.targets[0].id)                  # text of a .sql file of the repository
            elif isinstance(value, ast.JoinedStr) and all(
                    isinstance(v, ast.Constant) or (isinstance(v, ast.FormattedValue)
                                                    and isinstance(v.value, ast.Name) and v.value.id in names)
                    for v in value.values):
                names.add(node.targets[0].id)
    return names


def classify(arg, constants):
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return "literal"
    if isinstance(arg, ast.Name) and arg.id in constants:
        return "constant"
    if isinstance(arg, ast.Name) and arg.id in PASS_THROUGH:
        return "helper"
    if isinstance(arg, ast.JoinedStr):
        parts = [v.value for v in arg.values if isinstance(v, ast.FormattedValue)]
        if all(isinstance(p, ast.Name) and p.id in constants for p in parts):
            return "fixed fragments"
        return None
    if isinstance(arg, ast.Call) and isinstance(arg.func, ast.Attribute) and arg.func.attr == "read_text":
        target = ast.unparse(arg.func.value)
        if ".sql" in target:
            return ".sql file"
    return None


def static_check():
    counts, findings = {}, []
    files = [p for p in ROOT.rglob("*.py") if ".git" not in p.parts and "venv" not in p.parts]
    for path in sorted(files):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        constants = module_string_constants(tree)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and node.args):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
            if name not in SQL_CALLS:
                continue
            kind = classify(node.args[0], constants)
            rel = path.relative_to(ROOT).as_posix()
            if kind is None:
                text = ast.unparse(node.args[0])
                reason = next((r for (f, snippet), r in REVIEWED.items() if f == rel and snippet in text), None)
                kind = "reviewed identifiers" if reason else "UNREVIEWED"
                findings.append((rel, node.lineno, kind, reason or text[:80]))
            counts[kind] = counts.get(kind, 0) + 1
    total = sum(counts.values())
    print(f"Part 1 · static check of {len(files)} Python files: {total} SQL calls")
    for kind in ("literal", "constant", "fixed fragments", ".sql file", "helper", "reviewed identifiers", "UNREVIEWED"):
        if kind in counts:
            print(f"    {kind:22s} {counts[kind]:4d}")
    for rel, line, kind, info in findings:
        print(f"    {rel}:{line}  [{kind}]  {info}")
    return counts.get("UNREVIEWED", 0) == 0


def live_check():
    test_url = os.environ.get("TEST_DATABASE_URL", "postgresql:///teamsql_emir_test")
    os.environ["DATABASE_URL"] = test_url
    os.environ.setdefault("SECRET_KEY", "nfr03-check-secret")
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import psycopg
    from payment_concurrency_test import Fixture
    from app import create_app

    fx = Fixture()
    app = create_app()
    app.config.update(TESTING=True)
    client = app.test_client()
    with client.session_transaction() as session:
        session["user_id"] = fx.brand_id
        session["csrf_token"] = "t"
    collaboration_id = fx.new_collaboration()
    attacks = ["' OR '1'='1", "1; DROP TABLE payments; --", "1) OR (1=1", "%' --"]
    results = []
    try:
        for text in attacks:
            for url in (f"/campaigns?keyword={text}", f"/collaborations?status={text}",
                        f"/collaborations?campaign_id={text}", f"/payments?status={text}",
                        f"/reports/campaigns?page={text}"):
                status = client.get(url, query_string=None).status_code
                results.append((url, status, status in (200, 400)))
            response = client.post(f"/collaborations/{collaboration_id}/payments",
                                   data={"csrf_token": "t", "amount": text, "note": text})
            results.append((f"POST payment amount={text!r}", response.status_code, response.status_code == 200))
        # a valid payment whose note is an injection string is stored as plain text
        note = "'); DELETE FROM payments; --"
        client.post(f"/collaborations/{collaboration_id}/payments",
                    data={"csrf_token": "t", "amount": "10", "note": note})
        with psycopg.connect(test_url) as conn:
            stored = conn.execute("SELECT note FROM payments WHERE collaboration_id = %s", (collaboration_id,)).fetchone()
            tables = conn.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'").fetchone()[0]
        results.append(("injection text stored literally as a note", stored and stored[0], bool(stored) and stored[0] == note))
        results.append(("all 13 tables still exist", tables, tables == 13))
    finally:
        fx.clean()
    print(f"\nPart 2 · live check: {len(results)} injection attempts against filters and forms")
    failed = [r for r in results if not r[2]]
    for name, value, ok in results[-2:] + failed:
        print(f"    {'ok  ' if ok else 'FAIL'} {name}: {value}")
    print(f"    {len(results) - len(failed)} of {len(results)} handled as plain values")
    return not failed


if __name__ == "__main__":
    ok = static_check()
    if "--live" in sys.argv:
        ok = live_check() and ok
    print(f"\nNFR-03 {'PASSED' if ok else 'FAILED'}")
    sys.exit(0 if ok else 1)
