# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0] - 2026-08-31

First release.

### Added

- 17 read-only diagnostic checks across six categories: performance, indexes,
  maintenance, activity, configuration and replication.
- Three output formats: a rich terminal report, a standalone HTML file with no
  external assets, and JSON for pipelines.
- Exit-code contract (`0` clean, `1` findings at or above `--fail-on`, `2` the
  scan could not run) so a scan can gate a deployment.
- Filtering by check id (`--only`, `--skip`), by category (`--category`) and by
  severity (`--min-severity`).
- Per-site thresholds through a TOML file (`--config`), validated on load.
- Graceful degradation: a missing extension, an older server or an unprivileged
  role skips the affected check with a stated reason instead of failing the scan.
- Bounded connection and statement timeouts, both configurable.

[Unreleased]: https://github.com/CrisandersonLacerda/pgscope/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/CrisandersonLacerda/pgscope/releases/tag/v0.1.0
