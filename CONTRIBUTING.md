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

- **Read-only.** `SELECT` only. Never `pg_terminate_backend`, never DDL. Remediation
  is text for a human to run, not something the tool executes.
- **Parameters, not string formatting.** Values reach SQL through `%s` placeholders.
  The one exception is a generated list of placeholders, never a value.
- **Thresholds in `config.py`.** No magic numbers inside a check. If a site might
  reasonably want a different limit, it belongs in `Thresholds`.
- **Honest severity.** `CRITICAL` means the database is at risk now. Reserve it.
  When in doubt, one level lower.
- **Degrade, do not fail.** If the check needs an extension, a version or a role,
  declare it in `meta` or override `skip_reason` so the scan reports why it did
  not run.
- **Tests.** A verdict test in `tests/test_checks.py` using `ScriptedConnection`
  (no database required), and, if the SQL is non-trivial, coverage from the
  integration suite.
- **Evidence a human can act on.** Table names, sizes, and where useful, the exact
  statement to run. Raw counters without context are not evidence.

## Style

`ruff` and `mypy --strict` are enforced in CI. Comments explain why, not what;
if a SQL fragment is subtle (a prefix match on `indkey`, for instance), say so in
a comment rather than leaving the next reader to work it out.
