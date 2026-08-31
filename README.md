# pgscope

[![CI](https://github.com/CrisandersonLacerda/pgscope/actions/workflows/ci.yml/badge.svg)](https://github.com/CrisandersonLacerda/pgscope/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14-blue)](https://www.python.org/)
[![PostgreSQL](https://img.shields.io/badge/postgresql-12%20%E2%80%93%2017-336791)](https://www.postgresql.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

A read-only PostgreSQL health and performance scanner. One command connects to a
database, runs 17 diagnostic checks against the system catalogs, and reports what
actually needs attention — each finding with its evidence and the statement that
fixes it.

It is built for the moment a database "feels slow" and nobody knows why: instead of
opening `pg_stat_activity`, `pg_stat_user_indexes` and `pg_stat_statements` in three
tabs and remembering the right joins, you run one command and read the answer.

```bash
pgscope scan --dsn postgresql://postgres@localhost/appdb
```

```
┌──────────────────────────────── pgscope ────────────────────────────────┐
│ server      PostgreSQL 16.14                                            │
│ database    appdb @ localhost:5432                                      │
│ extensions  pgstattuple, plpgsql                                        │
│ started     2026-08-31T03:23:08+00:00                                   │
└─────────────────────────────────────────────────────────────────────────┘

INDEXES Foreign keys without an index  [fk_without_index]
┌─  MEDIUM  1 foreign key(s) without a supporting index ──────────────────────────────────────┐
│ Child tables below 1,000 rows are ignored. The largest affected child table holds 120,000   │
│ rows.                                                                                       │
│                                                                                             │
│ constraint               child_table  columns      child_rows  suggested                    │
│ orders_customer_id_fkey  orders       customer_id  120,000     CREATE INDEX CONCURRENTLY    │
│                                                                ON orders (customer_id);     │
│                                                                                             │
│ fix  Create an index whose leading columns match the FK columns, in the same order. The     │
│ suggested statement is included with each row.                                              │
└─────────────────────────────────────────────────────────────────────────────────────────────┘

MAINTENANCE Sequences nearing their maximum  [sequence_exhaustion]
┌─  CRITICAL  1 sequence(s) above 60% of their range ─────────────────────────────────────────┐
│ The most consumed sequence is at 97.79% of its maximum value.                               │
│                                                                                             │
│ sequence     last_value     max_value      consumed  increment                              │
│ almost_full  2,100,000,000  2,147,483,647  97.79%    1                                      │
│                                                                                             │
│ fix  For a 32-bit key, migrate the column to bigint (add a new column, backfill, swap)      │
│ before the ceiling is reached.                                                              │
└─────────────────────────────────────────────────────────────────────────────────────────────┘

┌─────────── summary ────────────┐
│ critical  1                    │
│     high  0                    │
│   medium  5                    │
│      low  3                    │
│     info  1                    │
│                                │
│ 17 checks - 1 skipped in 0.05s │
└────────────────────────────────┘

skipped checks
  top_queries             missing extension: pg_stat_statements
```

## Why

Most PostgreSQL incidents are not exotic. They are an unindexed foreign key, a
forgotten `idle in transaction` session pinning the vacuum horizon, a replication
slot from a decommissioned replica quietly filling the disk, or a server still
running the packaging defaults. The knowledge to find these is scattered across
blog posts and half-remembered catalog queries.

pgscope encodes that knowledge as executable checks, each one carrying its own
rationale so the report teaches rather than just alerts.

## Install

```bash
pip install pgscope
```

From source:

```bash
git clone https://github.com/CrisandersonLacerda/pgscope
cd pgscope
pip install -e ".[dev]"
```

Requires Python 3.11+ and PostgreSQL 12 or newer. The only runtime dependencies are
`psycopg`, `rich` and `typer`.

## Usage

```bash
# full scan, human-readable output
pgscope scan --dsn postgresql://postgres@localhost:5432/appdb

# a shareable HTML report, no web server or external assets needed
pgscope scan -d "$DATABASE_URL" --format html --output report.html

# JSON for pipelines and for diffing two scans
pgscope scan -d "$DATABASE_URL" --format json --output scan.json

# only what matters right now, during an incident
pgscope scan -d "$DATABASE_URL" --category activity --min-severity high

# gate a deploy: exit 1 if anything critical shows up
pgscope scan -d "$DATABASE_URL" --fail-on critical --quiet

# what can it check?
pgscope checks
```

The password is never taken as an argument. Use `PGPASSWORD`, a `~/.pgpass` entry, or
put it in the DSN through your secret manager. The DSN itself can come from
`PGSCOPE_DSN` or `DATABASE_URL`.

### Options

| Option | Default | Purpose |
| --- | --- | --- |
| `--dsn`, `-d` | `$PGSCOPE_DSN`, `$DATABASE_URL` | libpq connection string |
| `--format`, `-f` | `terminal` | `terminal`, `html` or `json` |
| `--output`, `-o` | stdout | write the report to a file |
| `--only` | all | run a specific check id (repeatable) |
| `--skip` | none | exclude a check id (repeatable) |
| `--category`, `-c` | all | limit to a category (repeatable) |
| `--min-severity` | `info` | hide findings below this level |
| `--fail-on` | `high` | severity that makes the process exit 1 (`never` disables) |
| `--config` | none | TOML file with a `[thresholds]` table |
| `--timeout` | `15000` | per-statement timeout, in milliseconds |
| `--connect-timeout` | `10` | connection timeout, in seconds |
| `--include-expensive` | off | also run checks that read table data |
| `--quiet`, `-q` | off | suppress per-check progress on stderr |

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | scan completed, nothing at or above `--fail-on` |
| `1` | scan completed, findings at or above `--fail-on` |
| `2` | the scan could not run (bad DSN, connection refused, invalid options) |

## Technical sheet

### The checks

| id | category | what it looks at | requires |
| --- | --- | --- | --- |
| `top_queries` | performance | statements ranked by accumulated execution time | `pg_stat_statements`, PG 13+ |
| `cache_hit_ratio` | performance | buffer hits vs disk reads for the database | — |
| `seq_scan_heavy` | performance | large tables read mostly by sequential scan | — |
| `unused_indexes` | indexes | non-constraint indexes with no recorded scans | — |
| `duplicate_indexes` | indexes | indexes with identical keys, opclasses and predicate | — |
| `invalid_indexes` | indexes | indexes left `indisvalid = false` by a failed build | — |
| `fk_without_index` | indexes | FK columns that are not the prefix of any valid index | — |
| `vacuum_backlog` | maintenance | dead/live tuple ratio per table | — |
| `stale_statistics` | maintenance | tables never analysed or analysed long ago | — |
| `xid_wraparound` | maintenance | frozen xid age vs `autovacuum_freeze_max_age` | — |
| `sequence_exhaustion` | maintenance | non-cycling sequences near their ceiling | — |
| `table_bloat` | maintenance | measured free space in the largest tables | `pgstattuple`, opt-in |
| `blocking_locks` | activity | sessions waiting on a lock, paired with the blocker | `pg_monitor` |
| `long_running_queries` | activity | active statements past the threshold | `pg_monitor` |
| `idle_in_transaction` | activity | transactions left open and idle | `pg_monitor` |
| `connection_saturation` | activity | client connections vs usable slots | `pg_monitor` |
| `config_audit` | configuration | durability, visibility and sizing settings | — |
| `replication_slots` | replication | inactive or lost slots, standby replay lag | PG 13+ |

Checks that cannot run are reported as skipped, with the reason. A missing extension,
an older server or an unprivileged role degrades the scan; it never aborts it.

### Read-only by construction

The scanner never writes, and that is enforced in three layers rather than promised:

1. The session is opened with `SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY`,
   so a write would be rejected by the server itself.
2. Every statement runs under `statement_timeout`, so no check can pin a lock or hang
   a scan against a busy production server.
3. Checks receive a connection and return findings. They never write, never print, and
   never call `pg_terminate_backend` or anything else that changes server state —
   remediation is printed for a human to run deliberately.

The one check that reads user data rather than catalogs (`table_bloat`, via
`pgstattuple_approx`) is marked expensive and stays off unless requested with
`--include-expensive` or named in `--only`.

### Privileges

A plain user gets most of the scan. Granting `pg_monitor` unlocks the activity checks,
because otherwise `pg_stat_activity` hides other users' queries:

```sql
CREATE ROLE pgscope LOGIN PASSWORD 'redacted';
GRANT pg_monitor TO pgscope;
```

Superuser is never required.

### Architecture

```
cli.py        argument parsing, exit codes, output selection
  runner.py   runs checks, times them, converts failures into results
    checks/   one module per category; each check is a class with SQL and a verdict
  report/     terminal (rich), standalone HTML, JSON — interchangeable
  models.py   Severity, Finding, CheckResult, ScanReport — plain dataclasses
  config.py   every threshold in one place, overridable from TOML
```

The separation earns its keep in two ways: a check can be tested without a renderer,
and a renderer can be tested without a database. A check that raises is caught by the
runner and reported as an error — one broken check never costs you the other sixteen
answers during an incident.

Adding a check is one class and one decorator:

```python
@register
class MyCheck(Check):
    meta = CheckMeta(
        id="my_check",
        title="Something worth knowing",
        category=Category.PERFORMANCE,
        description="One line for the catalogue.",
        rationale="Why this matters, in the report itself.",
    )

    def run(self, conn, ctx, thresholds):
        rows = query(conn, "SELECT ...")
        if not rows:
            return []
        return [self.finding(Severity.MEDIUM, "title", "detail", remediation="do this")]
```

### Tuning thresholds

Every number a check compares against lives in `config.py` and can be overridden per
site, so a reporting warehouse and an OLTP database do not have to share limits:

```toml
# pgscope.toml
[thresholds]
seq_scan_min_rows = 200000
dead_tuple_ratio_warn = 0.35
long_query_seconds = 900
unused_index_min_bytes = 52428800
```

```bash
pgscope scan -d "$DATABASE_URL" --config pgscope.toml
```

Unknown keys and wrong types are rejected at load time rather than silently ignored.

## Development

```bash
pip install -e ".[dev]"

ruff check .          # lint
mypy                  # strict type checking
pytest                # unit tests, no database needed
```

The unit suite runs without PostgreSQL. Integration tests execute every check against a
real server and are opt-in:

```bash
export PGSCOPE_TEST_DSN="postgresql://postgres@localhost:5432/postgres"
pytest -m integration
```

CI runs lint, type checks and the unit suite on Python 3.11–3.14, plus the integration
suite against PostgreSQL 14, 16 and 17 service containers. The full run — 213 tests —
covers 97% of the package.

`tests/fixtures/seed.sql` builds a database with one of each problem the scanner looks
for (an unindexed foreign key, a duplicate index, an index nothing reads, a sequence at
97% of its range, churn for bloat), which is what CI scans end to end.

## Known limitations

- Counters from `pg_stat_*` are cumulative since the last statistics reset. The
  `unused_indexes` check reports that timestamp for exactly this reason: an index that
  looks unused may only be serving a month-end job that has not run yet.
- `pg_stat_statements` must be in `shared_preload_libraries` and requires a server
  restart to enable. Without it, `top_queries` is skipped rather than approximated.
- Bloat is measured, not estimated. That is accurate but reads the table, so it is
  opt-in and capped to the 25 largest tables.
- The scan covers one database per run. A cluster with several databases needs one
  invocation per database, since most catalog views are database-local.

## License

MIT — see [LICENSE](LICENSE).
