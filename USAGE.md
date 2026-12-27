# fii-docs-watcher — command reference

Downloads the documents that Brazilian real-estate funds (FII) and FIAGRO publish on Fundos.NET,
files them by delivery date, and keeps the last `N` days as a reading queue.

```bash
fii-docs-watcher doctor                                   # check the environment
fii-docs-watcher add 08.431.747/0001-06 --ticker HGBS11
fii-docs-watcher run                                      # the daily sweep
fii-docs-watcher run --monitor                            # the frequent profile
```

`python -m fii_docs_watcher …` is the same command. Without a subcommand it prints the help.

Then open `documents_root/_inbox/<today>.md` for what arrived today.

## Scheduling

Schedule both profiles, or run the [container](#docker), which schedules itself.

```cron
0 8 * * *       cd /srv/fii && .venv/bin/fii-docs-watcher run
0 0,9-23 * * *  cd /srv/fii && .venv/bin/fii-docs-watcher run --monitor
```

Always keep the daily `run`: it catches whatever the monitor misses, older re-filings included.

A run can take minutes. Fundos.NET answers in about 0.3 or about 60 seconds.

## Naming a fund

`list`, `rm` and `ticker` take a `QUERY`:

1. the exact ticker or the fund's CNPJ, with or without punctuation, whole or just its first 8
   digits;
2. if none fits, part of the name, ticker or CNPJ. Accents and case do not matter.

Quote a name with spaces. When `rm` or `ticker` gets only part of a name, you choose from the
matches or confirm the single one. Without a terminal it is refused (exit `2`), so scripts must use
the ticker or the CNPJ.

## Everyday commands

`-c PATH`/`--config PATH` and `-v`/`--verbose` work before or after any command.

### `run [--monitor] [--dry-run]`

One complete pass, then exit. Safe to repeat: nothing is downloaded twice.

| | `run` | `run --monitor` |
|---|---|---|
| Dates covered | `discovery.days` | `discovery.monitor_days` |
| Funds queried | all | those that filed something new |
| New share classes, audit, structured filings | yes | no |

`--dry-run` resolves the funds that need it and stops before looking for documents.

### `status`

Shows the windows, the documents by state, gaps that no run covered, and the structured filings.

| State | Meaning |
|---|---|
| `discovered`, `downloading` | queued, in flight |
| `available` | on disk |
| `failed` | retried by later runs, up to five attempts |
| `skipped` | not in `download.formats` |
| `superseded` | replaced by a re-filing, file deleted |
| `abandoned` | its fund left the watch list before the download |
| `purged` | aged out, file deleted |

### `list [QUERY]`

Shows the registered funds, ordered by ticker, with one row per share class. What all of them have
in common is printed once, above the table.

`CONFIRMED` reads `not yet` until the first downloaded document proves the CNPJ.

### `add QUERY`

Follows a fund, given its CNPJ or part of its name.

```bash
fii-docs-watcher add 08.431.747/0001-06 --ticker HGBS11
fii-docs-watcher add 08431747000106
fii-docs-watcher add "kinea renda"
```

When several names match, choose one from the list. Without a terminal, use the CNPJ. The names
come from the CVM registry, which has no tickers: `add KNRI11` finds nothing.

| Option | Effect |
|---|---|
| `--ticker TICKER` | The prefix of the fund's filenames. |
| `--this-entity-only` | Follow only this entity, not the fund's other share classes. |
| `--cnpj CNPJ`, `--name TEXT` | Force one reading of the query. |

A fund's CNPJ also covers its share classes; a class's CNPJ covers only that class. Repeating `add`
on a registered fund changes only the options you give.

### `rm QUERY`

Stops following a fund, after a confirmation. Documents still queued are not downloaded.

```bash
fii-docs-watcher rm HGBS11
fii-docs-watcher rm 08431747 --yes
```

| Option | Effect |
|---|---|
| `-y`, `--yes` | Do not ask. Needs the exact ticker or CNPJ. |
| `--delete-documents` | Also delete the fund's downloaded documents now. |

Without `--delete-documents` the files age out normally. Its `.ficha.pdf` cards always do, and its
folder in `_reports/` stays until you delete it. The previous watch list is kept as
`funds.yaml.bak`.

### `ticker QUERY`

Sets the ticker of a registered fund, asking for it, or with `--set TICKER` or `--clear`.

```bash
fii-docs-watcher ticker 12005956 --set KNRI11
```

Files already downloaded keep their names. A fund without a ticker gets it from its own
distribution notice, in the first `history sync` that finds one; a ticker you set is never replaced.

## Setup and maintenance

### `doctor`

Checks the configuration in use, both roots, both databases, Fundos.NET and the CVM registry. Run
it first on a new machine.

### `history sync | report | status`

Keeps the structured filings (Rendimentos e Amortizações, and the monthly, quarterly and annual
Informes) permanently, whatever the retention window. `run` already does a `sync`.

```bash
fii-docs-watcher history sync                     # download what is new, write cards and reports
fii-docs-watcher history sync --max-downloads 20  # spread a long first backfill
fii-docs-watcher history report                   # rewrite the reports, without the network
fii-docs-watcher history status                   # what is stored, per fund and type
```

The first sync of a fund goes back `history.months` and can take a while. If interrupted, the next
one resumes.

It writes:

- a `.ficha.pdf` card in the day's directory, for each new filing inside the retention window;
- `_reports/<fund>/…_evolutivo.pdf`, the last six months of the Informe Mensal side by side;
- `_reports/Informe-Mensal.csv` and `_reports/Informe-Trimestral.csv`, with every fund, one row per
  form line. Both are rewritten on every sync. Load them in Power Query with `;`, UTF-8 and the
  Portuguese locale, and filter by `ativo`. `periodo` says whether a value covers the month, the
  quarter or the semester, and `base` which value of the line it is.

### `audit`

Reports documents of a registered fund that `run` did not capture. It downloads nothing. If the same
fund keeps appearing, delete that entity from `funds.yaml`; the next `run` resolves it again.

### `reconcile`

Repairs what an interrupted run left. `run` already does this.

### `purge`

Deletes the days older than `retention.days`. `run` already does this.

`reconcile`, `purge` and `rm` exit `3` while a run is in progress.

## Exit codes

| Code | Meaning |
|---:|---|
| `0` | clean, or cancelled by you |
| `1` | finished, but something failed and was skipped |
| `2` | invalid configuration or arguments, or a query that does not settle on one fund |
| `3` | another run is in progress |

## Configuration

```bash
cp config.example.toml config.toml
```

The first file found is used:

1. `--config PATH`
2. `$FII_WATCHER_CONFIG`
3. `./config.toml`
4. `./fii-docs-watcher.toml`
5. `~/.config/fii-docs-watcher/config.toml`
6. built-in defaults, with a warning

Relative paths start from the directory you run in. Any key except `source.timezone` can be
overridden by an environment variable, which wins over the file:

```bash
FII_WATCHER_RETENTION_DAYS=14 fii-docs-watcher run
```

| Key | Default | Meaning |
|---|---|---|
| `paths.data_root` | `./var/data` | Private state. Must be on a local disk, not SMB or NFS. |
| `paths.documents_root` | `./var/documents` | The archive, the directory to share. |
| `retention.days` | `7` | Dates kept, including today. |
| `discovery.days` | `retention.days` | Dates covered by `run`; at most `retention.days`. |
| `discovery.monitor_days` | `2` | Dates covered by `run --monitor`; at most `discovery.days`. |
| `download.formats` | `["pdf"]` | `pdf`, `xml` or both. Adding one later also fetches what was skipped. |
| `download.stale_part_hours` | `6` | Age at which an abandoned partial download is deleted. |
| `history.enabled` | `true` | Whether `run` updates the structured filings. |
| `history.months` | `24` | Months of structured filings per fund. |
| `history.revalidate_months` | `6` | How far back each sync looks for re-filings. |
| `audit.frequency` | `daily` | `daily`, `weekly` or `never`. |
| `files.directory_mode` | `0o755` | Mode of the directories in the archive. |
| `files.file_mode` | `0o644` | Mode of the files in the archive. |
| `logging.level` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`. |
| `logging.format` | `text` | `text` or `json`. |
| `logging.file` | none | Also write the log to this file. |
| `source.timezone` | `America/Sao_Paulo` | The source's timezone. Only the file can set it. |
| `source.read_timeout_seconds` | `120` | Do not go below 90: good answers take up to 60 seconds. |
| `source.connect_timeout_seconds` | `15` | |
| `source.page_length` | `200` | 200 is the source's maximum. |
| `source.min_request_interval_seconds` | `1.5` | Pause between requests. |
| `source.max_retries` | `3` | Retries after a temporary failure. |
| `source.backoff_base_seconds` | `2` | First wait between retries. |
| `source.backoff_max_seconds` | `30` | Longest wait between retries. |
| `source.max_response_bytes` | `104857600` | Largest response accepted. |
| `source.base_url` | Fundos.NET | |
| `source.user_agent` | identifies this tool | Keep it identifiable. |
| `cvm.registry_url` | CVM open data | |
| `cvm.refresh_interval_hours` | `24` | Age at which the registry is downloaded again. |
| `cvm.read_timeout_seconds` | `180` | |
| `cvm.max_response_bytes` | `104857600` | Largest registry download accepted. |

Set `NO_COLOR` to turn off colours on a terminal.

## The watch list

`data_root/funds.yaml` can be edited by hand. Comments are kept, and an edit made during a run wins.

```yaml
scopes:
  - cnpj: "08.431.747/0001-06"   # required, always quoted
    ticker: "HGBS11"
    scope: fund_and_classes      # or this_entity_only
    history_months: 60           # overrides history.months for this fund
```

The tool fills in everything else. Deleting a fund's block has the effect of `rm`.

## The archive

```
documents_root/
  _inbox/2026-08-14.md               what arrived that day, with links
  _reports/                          written by `history`
  2026-08-13/                        delivery date
    ABCD11_Informes-Periodicos_1450363_V01.pdf
    ABCD11_Rendimentos_1450370_V01.ficha.pdf
  .tmp/                              downloads in progress
```

After days offline, the documents go to the dates they were delivered on, and today's index lists
them all. When a fund re-files a document only the new version is kept; the index names the old one
under **Superseded versions**.

`data_root` also holds the databases: `manifest.sqlite` and `history.sqlite`. Do not share it.

## Docker

```bash
cp config.example.toml config.toml
cp .env.example .env
docker compose up -d
```

To update: `docker compose pull && docker compose up -d`.

Run any command in a new container:

```bash
docker compose run --rm watcher doctor
docker compose run --rm watcher add "kinea renda"
```

Or define an alias in `~/.zshrc` or `~/.bashrc`, with one of these:

```bash
alias fii-docs-watcher='docker compose -f /path/to/compose.yaml run --rm watcher'
alias fii-docs-watcher='docker exec -it -u 1000:1000 fii-docs-watcher fii-docs-watcher'
```

`docker exec` needs `-u` with the `PUID:PGID` of `.env`; without it the command runs as root and
leaves files the scheduled run cannot write.

`config.toml` works as it does outside the container, except for the two `paths` keys, which the
image fixes. `.env` holds the rest:

| Variable | In `.env.example` | If unset | Meaning |
|---|---|---|---|
| `IMAGE_TAG` | `latest` | `latest` | Image version; `0.9.0` pins one. |
| `DOCUMENTS_PATH` | `./documents` | `./documents` | The archive on the host. Mount it whole. |
| `DATA_PATH` | `./data` | `./data` | Private state on the host. Must be a local disk. |
| `PUID` / `PGID` | `1000` | `1000` | Owner of the files. |
| `MONITOR_SCHEDULE` | `0 0,9-23 * * *` | `0 7-23 * * *` | When `run --monitor` fires. |
| `MONITOR_ENABLED` | `true` | `true` | |
| `SWEEP_SCHEDULE` | `0 8 * * *` | `10 5 * * *` | When `run` fires. |
| `SWEEP_ENABLED` | `true` | `true` | The monitor cannot run without the sweep. |
| `RUN_ON_START` | `sweep` | `sweep` | What a start runs: `sweep`, `monitor` or `none`. |

Schedules are five-field cron expressions in `source.timezone`. A firing that lands during another
run is skipped. `RUN_SCHEDULE` and `RUN_ON_START=true|false` are old spellings, still accepted with
a warning.

## Troubleshooting

| Symptom | What to do |
|---|---|
| "no config file found; using built-in defaults" | Run where `config.toml` is, or pass `--config`. |
| Exit `3` | A run is in progress; try again later. Never delete `watcher.lock`. |
| A fund stays `UNRESOLVED` | Run `run --dry-run` and read the error. The CNPJ may not be a FII or FIAGRO, or the CVM registry was unavailable. |
| `CRITICAL` about a CNPJ | The document belongs to another fund and was not kept. Delete the wrong entity from `funds.yaml`; the next `run` resolves it again. |
| Documents stay `failed` | Run with `--verbose` to see why. |
| Nothing new for days | Usually normal. `audit` shows whether something was missed. |
