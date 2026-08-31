# Contributing

Bug reports, new checks and better heuristics are all welcome.

## Setup

```bash
git clone https://github.com/CrisandersonLacerda/pgscope
cd pgscope
python -m venv .venv && . .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

## Before opening a pull request

```bash
ruff check .
mypy
pytest
```

For anything that touches SQL, also run the integration suite against a real
server:

```bash
createdb pgscope_test
psql -d pgscope_test -f tests/fixtures/seed.sql
export PGSCOPE_TEST_DSN="postgresql://postgres@localhost:5432/pgscope_test"
pytest -m integration
```

The seed script plants one of each problem the scanner looks for, so a scan of
that database should light up most of the catalogue.

## Adding a check

A check is one class in `src/pgscope/checks/<category>.py`:

```python
@register
class MyCheck(Check):
    meta = CheckMeta(
        id="my_check",
        title="Something worth knowing",
        category=Category.PERFORMANCE,
        description="One line, shown by `pgscope checks`.",
        rationale="Why it matters. This ends up in the report, so write it for a reader.",
        requires_extensions=(),          # e.g. ("pg_stat_statements",)
        min_server_version=100000,       # e.g. 130000 for PostgreSQL 13+
        expensive=False,                 # True if it reads table data
    )

    def run(self, conn, ctx, thresholds):
        rows = query(conn, _MY_SQL, (thresholds.some_limit,))
        if not rows:
            return []
        return [
            self.finding(
                Severity.MEDIUM,
                "What was found",
                "What it means, with the numbers that matter.",
                remediation="The statement or decision that fixes it.",
                evidence=[{"table": r["name"], "size": human_bytes(r["bytes"])} for r in rows],
            )
        ]
```

What the review will look for:

- **Read-only.** `SELECT` only. No `pg_terminate_backend`, no DDL. Remediation is
  text a human runs; the tool never runs it.
- **Placeholders instead of string formatting.** Values reach SQL through `%s`. The
  one thing that gets built as a string is a list of placeholders, never a value.
- **Thresholds in `config.py`.** No magic numbers inside a check. If somebody could
  reasonably want a different limit, put it in `Thresholds`.
- **Honest severity.** `CRITICAL` means the database is at risk right now, so keep it
  for those cases. If you are unsure, go one level lower.
- **Degrade instead of failing.** If your check needs an extension, a server version
  or a role, declare it in `meta` or override `skip_reason`, so the scan can say why
  it did not run.
- **Tests.** A verdict test in `tests/test_checks.py` using `ScriptedConnection`, no
  database required. If the SQL is at all tricky, cover it in the integration suite
  as well.
- **Evidence somebody can act on.** Table names, sizes, and where it helps, the exact
  statement to run. A raw counter with no context does not help anyone.

## Style

`ruff` and `mypy --strict` run in CI. Write comments about why the code does
something, not what it does. If a SQL fragment is subtle, like the prefix match on
`indkey`, leave a note instead of making the next person work it out.
