# Changelog

What changes for whoever runs `fii-docs-watcher`. Versions follow
[Semantic Versioning](https://semver.org/); before 1.0.0, a minor release may be incompatible.

## [Unreleased]

## [0.9.0] - 2026-12-27

### Added
- `add QUERY` takes a CNPJ, with or without punctuation, or part of a name. `--cnpj` and `--name` still work and force one reading.
- `add` says how many names matched when it cannot show them all.
- `CHANGELOG.md`.

### Changed
- `list`, `rm` and `ticker` look for an exact ticker or CNPJ before part of a name.
- `rm` and `ticker` never act on part of a name by themselves: you choose or confirm, even with `--yes`. Without a terminal they refuse and show what to type.
- `add` registers a single match by name directly, and refuses an impossible CNPJ instead of warning.
- The help groups commands by everyday use and maintenance, with examples. Running without a subcommand prints it; the exit code is still `2`.
- Errors say how to fix the command, unquoted names included.
- Cancelling a choice exits `0`.
- Shorter `README.md` and `USAGE.md`.

### Fixed
- `rm --yes` could remove the wrong fund: by a word in another fund's name, by a few digits of its CNPJ, by the CNPJ of one of its classes, or with an empty query.
- Repeating `add` on a registered fund erased its ticker and reset its scope.
- `ticker --set` together with `--clear` is an error; it used to clear.

### Upgrading
- No configuration, data, schedule or container changes.
- Scripts must name a fund by ticker or CNPJ (all 14 digits or the first 8) in `rm` and `ticker`, and by CNPJ in `add`.
- Scripts that repeated `add` to clear a ticker should use `ticker QUERY --clear`.

## [0.8.1] - 2026-12-07

### Added
- Distribution cards tell an amortisation from income, with separate 12-month sums and tables.

### Fixed
- Distribution notices in the layout used before 2023 are read.

### Upgrading
- `history.sqlite` is upgraded on first use, and older versions no longer open it. Cards already written are not redrawn.

## [0.8.0] - 2026-12-07

### Added
- Structured filings (distributions, and the monthly, quarterly and annual Informes) are kept permanently, with cards, a per-fund evolution PDF and CSVs under `_reports/`. See `history` in `USAGE.md`.
- `run` updates them after the documents. Turn it off with `history.enabled = false`.
- A fund without a ticker gets it from its distribution notice.
- `run` picks up share classes created after the fund was registered.

### Changed
- `add` returns at once; the next `run` finds the fund on Fundos.NET.
- `list` is ordered by ticker.
- `reconcile`, `purge` and `rm` exit `3` while a run is in progress.
- `audit` typed by hand always runs, whatever `audit.frequency` says.
- The container refuses a `MONITOR_ENABLED` or `SWEEP_ENABLED` that is neither true nor false.
- `.env.example` schedules the monitor at midnight and hourly from 09:00 to 23:00, and the sweep at 08:00.

### Removed
- `resolve`: use `run --dry-run`.
- `run --skip-audit`: use `audit.frequency`.
- `add --no-resolve`: it is now the only behavior.

### Upgrading
- The first `run` fetches 24 months of structured filings per fund and can take most of an hour. To spread it, run `history sync --max-downloads N` first.
- `compose.yaml` keeps the private data in `DATA_PATH` (`./data`) instead of the `fii-data` volume. Before starting the new version, stop the container and copy the volume's contents there, or the watch list will look empty:

  ```bash
  docker run --rm -v <project>_fii-data:/from -v "$PWD/data":/to alpine cp -a /from/. /to/
  ```

- Native installs need the new dependency: run `pip install -e .` again.
- Schedules already set in `.env` are unchanged.

## [0.7.0] - 2026-08-28

### Added
- `run --monitor`, a cheap profile to run often beside the daily `run`. It queries only the funds that filed something.
- `discovery.days` and `discovery.monitor_days`.
- The container schedules both: `MONITOR_SCHEDULE`, `MONITOR_ENABLED`, `SWEEP_SCHEDULE` and `SWEEP_ENABLED`.

### Changed
- `RUN_ON_START` takes `sweep`, `monitor` or `none`.

### Upgrading
- `manifest.sqlite` is rebuilt on the first run. No archived file is lost, and a warning about gaps may appear until the next sweep.
- `RUN_SCHEDULE` and `RUN_ON_START=true|false` are still read, with a warning. Rename them.
- The monitor cannot be enabled without the sweep.

## [0.6.0] - 2026-08-27

### Added
- `cvm.max_response_bytes`.

### Changed
- Unreadable listing rows, and failures to replace or delete files, make `run` exit `1`.
- Only failures count towards the five attempts of a document. One that used them all is reported as failed on every run until it ages out.
- A damaged CVM registry file is refused as a whole, and the last good one stays in use.

### Fixed
- A document re-filed while it was being downloaded could be saved under the wrong version.
- The day's index showed `Inativo` documents as active.

## [0.5.0] - 2026-08-26

### Changed
- `source.timezone` can only be set in the configuration file.

### Upgrading
- Remove `FII_WATCHER_SOURCE_TIMEZONE` from the environment; setting it is now an error.

## [0.4.1] - 2026-08-24

### Changed
- `list` prints a table, and says once what all the funds have in common.

## [0.4.0] - 2026-08-19

### Changed
- When a fund re-files a document, only the new version is kept. The day's index names the replaced one under "Superseded versions".

### Upgrading
- `manifest.sqlite` is upgraded on first use, and older versions no longer open it. Keep a copy if you may need to go back.

## [0.3.0] - 2026-08-15

### Added
- FIAGRO, beside FII.

### Upgrading
- Do not go back to an older version with a FIAGRO registered: it finds nothing and says nothing.

## [0.2.1] - 2026-08-15

### Fixed
- `--version` and `--help` work in the container without a configuration file.

## [0.2.0] - 2026-08-15

First tagged release: a watch list by CNPJ or name, a daily archive by delivery date with a sliding
retention window, a daily index, and a container image that schedules itself.

### Changed
- Only PDFs are downloaded by default. For XML too, set `download.formats = ["pdf", "xml"]`.

[Unreleased]: https://github.com/Landlord7284/fii-docs-watcher/compare/v0.9.0...HEAD
[0.9.0]: https://github.com/Landlord7284/fii-docs-watcher/compare/v0.8.1...v0.9.0
[0.8.1]: https://github.com/Landlord7284/fii-docs-watcher/compare/v0.8.0...v0.8.1
[0.8.0]: https://github.com/Landlord7284/fii-docs-watcher/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/Landlord7284/fii-docs-watcher/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/Landlord7284/fii-docs-watcher/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/Landlord7284/fii-docs-watcher/compare/v0.4.1...v0.5.0
[0.4.1]: https://github.com/Landlord7284/fii-docs-watcher/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/Landlord7284/fii-docs-watcher/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/Landlord7284/fii-docs-watcher/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/Landlord7284/fii-docs-watcher/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/Landlord7284/fii-docs-watcher/releases/tag/v0.2.0
