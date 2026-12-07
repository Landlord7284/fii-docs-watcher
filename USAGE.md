# fii-docs-watcher — command reference

Downloads Brazilian real-estate fund (FII) and FIAGRO documents from Fundos.NET every day and files
them into per-day directories, so you can open today's folder and see what is new. It keeps a
sliding window of `N` days and deletes anything older; it is a reading queue, not an archive.

---

## Install

```bash
python -m venv .venv
.venv/bin/pip install -e .
```

Python 3.12 or newer. Three dependencies: `httpx`, `ruamel.yaml` and `tzdata`.

Either run it as `python -m fii_docs_watcher …` or, with the venv active, as `fii-docs-watcher …`.
This document uses the short form.

## Quick start

```bash
cp config.example.toml config.toml       # set data_root and documents_root
fii-docs-watcher doctor                  # check the environment
fii-docs-watcher add --name "fund name"
fii-docs-watcher run
```

Then open `documents_root/_inbox/<today>.md` for what arrived today, or the dated directories for
what was published on a given day.

To keep it current, schedule two profiles — cron, a systemd timer, whatever you already use. Each
takes a profile flag and no numbers, and exits with a meaningful code. `run` is the daily sweep;
`run --monitor` is a cheap frequent check that only queries funds with something new, and it relies
on the daily sweep as its backstop — schedule both. The sweep also brings the structured filings up
to date (see [`history`](#history-sync--report--status)), so they need no line of their own.

```cron
0 8 * * *     cd /srv/fii && /srv/fii/.venv/bin/fii-docs-watcher run >> /var/log/fii.log 2>&1
0 0,9-23 * * *   cd /srv/fii && /srv/fii/.venv/bin/fii-docs-watcher run --monitor >> /var/log/fii.log 2>&1
```

## Docker

```bash
cp config.example.toml config.toml
cp .env.example .env
docker compose up -d
```

The container schedules both profiles of the same one-shot `run` for you, so there is no cron line.
Everything else is one invocation at a time:

```bash
docker compose run --rm watcher doctor
docker compose run --rm watcher status
docker compose run --rm watcher add --name "fund name"   # interactive; a TTY is attached
```

Those start a new container, which goes through the entrypoint and drops to `PUID:PGID` on its own.
Running a command inside the container that is already up skips the entrypoint and therefore runs as
root, and what root writes there cannot be overwritten by the scheduled run afterwards. Pass the uid
explicitly.

### Alias - `~/.zshrc` or `~/.bashrc`

```bash
alias <alias_name>='docker compose -f /path/to/compose.yaml exec -u 1000:1000 watcher fii-docs-watcher'
```

or

```bash
alias <alias_name>='docker exec -it -u 1000:1000 <container_name> fii-docs-watcher'
```

Use the same numbers as `PUID`/`PGID` in `.env`. Set to `0`, the container runs as root and `-u` is
redundant; leaving them unset is not the same thing, since the entrypoint then defaults to 1000.

`config.toml` is mounted and configures the robot exactly as it does outside a container. `.env`
holds only what has no place in it:

| Variable | What it does |
|---|---|
| `IMAGE_TAG` | Which published image to run. Pin a version to make updates deliberate. |
| `DOCUMENTS_PATH` | Where the archive lands on the host. This is the directory you share. |
| `DATA_PATH` | Where the private state lands on the host. Must be a local filesystem. |
| `PUID` / `PGID` | The uid and gid that own what the robot writes. |
| `MONITOR_SCHEDULE` | When `run --monitor` fires. |
| `MONITOR_ENABLED` | `false` drops the monitor entirely. Enabling it requires the sweep to stay enabled. |
| `SWEEP_SCHEDULE` | When `run` fires. |
| `SWEEP_ENABLED` | `false` drops the sweep — only valid with the monitor disabled too. |
| `RUN_ON_START` | Which profile a container start runs: `sweep`, `monitor` or `none`. |

Schedules live here; how many days each profile covers lives in `[discovery]` in `config.toml` —
how often to look and how far back are different questions, and a change of cadence should not read
like a change of coverage. Both expressions are read in the source's timezone, so a time here means
what a directory name means. Five fields, not the six-field form whose first field is seconds.
Runs never overlap: a firing that lands mid-run is skipped, and a skipped sweep is logged as a
warning.

The catch-up on start is the sweep, because a container start usually follows a restart, an update
or downtime — the gap case, and the one the monitor's narrow window cannot see. Disabling both
profiles is refused: a scheduler that would fire nothing is a container pretending to work.

`RUN_SCHEDULE` and `RUN_ON_START=true|false` are the retired spellings. They are still read — as
`SWEEP_SCHEDULE` and `sweep|none` — and warned about, so an existing deployment keeps firing when it
always did.

Two constraints the compose file already satisfies, worth knowing before you change it:

- **`data_root` must be on a local filesystem.** `DATA_PATH` is bind-mounted into `/data`, so point
  it at local disk: SQLite in WAL mode and the run lock are both unreliable over SMB or NFS.
- **`documents_root` must be a single mount.** Downloads are staged in `.tmp/` inside it so the
  final rename is atomic; mounting `.tmp/` or a date directory separately puts them on a different
  filesystem and the robot refuses to start.

Inside the container `data_root` and `documents_root` are fixed at `/data` and `/documents` by the
image, so those two keys in your `config.toml` have no effect there — the host side of the mapping
is `DATA_PATH` and `DOCUMENTS_PATH`.

---

## Configuration

The config file is **discovered**, so `--config` is rarely needed. First match wins:

1. `--config PATH` — an explicit path that does not exist is an error, never a fallback
2. `$FII_WATCHER_CONFIG`
3. `./config.toml`
4. `./fii-docs-watcher.toml`
5. `~/.config/fii-docs-watcher/config.toml`
6. built-in defaults — **a warning says so**, because the defaults point at `./var/…` and you
   would otherwise be working on a different archive than you think

`doctor` prints which file it resolved.

Any value except `[source].timezone` can be overridden by environment variable, named `FII_WATCHER_<SECTION>_<KEY>`:

```bash
FII_WATCHER_RETENTION_DAYS=14 fii-docs-watcher run
FII_WATCHER_DOWNLOAD_FORMATS=xml fii-docs-watcher run
```

### Settings

| Key | Default | What it does |
|---|---|---|
| `paths.data_root` | `./var/data` | Private state: `funds.yaml`, `manifest.sqlite`, the lock, the CVM cache. **Must be on a local filesystem** — SQLite over SMB/NFS is not safe. |
| `paths.documents_root` | `./var/documents` | The archive. This is the one you share. |
| `retention.days` | `7` | Dates kept, **including today**. `N=7` on the 14th keeps the 8th to the 14th. |
| `discovery.days` | follows `retention.days` | Dates swept by `run`. Never more than `retention.days`. |
| `discovery.monitor_days` | `2` | Dates swept by `run --monitor`. Never more than `discovery.days`. |
| `download.formats` | `["pdf"]` | Which formats to keep. XML is opt-in. See [Choosing formats](#choosing-formats). |
| `download.stale_part_hours` | `6` | Age at which an orphaned `.part` file is swept. |
| `source.timezone` | `America/Sao_Paulo` | The zone the source publishes in, and therefore what "today" means for directory names, the retention frontier and the index. Never read from the host. The default is correct for Fundos.NET; changing it on an existing archive re-dates everything downloaded afterwards. |
| `source.read_timeout_seconds` | `120` | **Do not lower below ~90.** See [Why runs are slow](#why-runs-are-slow). |
| `source.page_length` | `200` | Listing page size. 200 is the server's ceiling; above it returns HTTP 500. |
| `source.min_request_interval_seconds` | `1.5` | Courtesy pause between requests. |
| `source.user_agent` | identifiable string | Sent on every request. Keep it identifiable. |
| `history.enabled` | `true` | `run` (never `run --monitor`) syncs the structured filings after the documents. |
| `history.months` | `24` | Months of structured-filing history kept per fund. `history_months:` on a fund in `funds.yaml` overrides it. |
| `history.revalidate_months` | `6` | How far back each `history sync` rechecks for re-filings and withdrawn filings. |
| `audit.frequency` | `daily` | `daily`, `weekly` or `never` — cadence of the global cross-check. |
| `files.directory_mode` / `file_mode` | `0o755` / `0o644` | Creation modes in the archive, so whoever mounts the share can read it. |
| `logging.level` / `format` | `INFO` / `text` | `format` may be `json`. Logs go to stdout/stderr; `logging.file` adds a file. Text is coloured on a terminal unless `NO_COLOR` is set. |

There are no credentials anywhere: the source is public and unauthenticated.

### Choosing formats

`downloadDocumento` serves PDF and XML from the same endpoint. **By default only the PDF is
archived**: this is a reading queue for people, and the XML is the same filing in a machine-readable
shape — the structured-filing history downloads its own, so keeping it here buys nothing unless
you want it yourself.

Ask for both:

```toml
[download]
formats = ["pdf", "xml"]
```

Where the format can be predicted from the listing — documents whose category or type says
"Estruturado" come back as XML — the decision is made **before the request**, so an unwanted format
costs no bandwidth. If the prediction turns out wrong, the file is still declined and a warning is
logged.

Declined documents are recorded in the manifest as `skipped`, not forgotten. Widen the list later
and the next `run` picks them up without needing to rediscover them.

---

## Commands

Every command accepts `--config PATH` and `--verbose`, before or after the command name.

### `run [--monitor]`

Runs the pipeline once and exits. **This is the only command a scheduler needs.**

In order: reconcile whatever a previous run left half-done → refresh the CVM registry snapshot →
resolve any fund that needs it, and any new share class the registry lists for a fund already
resolved → query the discovery window per entity → download what is
new → delete any version a re-filing has replaced → write the inbox index → purge past the frontier
→ run the global audit.

```bash
fii-docs-watcher run
fii-docs-watcher run --monitor      # the frequent profile
fii-docs-watcher run --dry-run      # resolve the funds that need it, stop before discovery
```

There are two profiles. Plain `run` sweeps `discovery.days` (which follows `retention.days` unless
you say otherwise) and runs the global audit. `run --monitor` sweeps the narrower
`discovery.monitor_days` and skips the audit and the new-class check. It also discovers differently: instead of querying
every fund, it reads the listing newest-first and queries only the funds that actually filed since
its last firing — which is what makes it cheap, and why a fund the listing does not match waits for
the sweep. Otherwise the two are the same: the same queue is drained, the same index written, and
purge and the retention frontier stay on `retention.days` in both.

The daily sweep is worth keeping even under a frequent monitor, because frequency is not coverage: a
two-day window sees today and yesterday however often it fires. What the sweep buys is the days a
longer outage swallowed, and re-filings of documents already archived — those keep their original
delivery date at the source, so only a query of the older day finds them. Accordingly, only a sweep
that reaches the retention frontier records progress; a monitor leaves the watermark alone and
`status` keeps reporting the gap.

Safe to run as often as you like. Rediscovering a document refreshes its status and never downloads
it again.

### `add`

Registers a fund. Give it a CNPJ, or a partial name to search for.

```bash
fii-docs-watcher add --cnpj 12.345.678/0001-90 --ticker ABCD11
fii-docs-watcher add --name "fund name"        # lists matches, you pick
```

You give **one** CNPJ; the robot works out the rest. Since RCVM 175 a fund's documents may be filed
by its share classes, each with its own CNPJ and its own Fundos.NET id, so registering a *fund*
CNPJ monitors the fund and its active classes. Registering a *class* CNPJ monitors only that class.

`--name` searches the CVM registry (local, instant) and shows the CNPJ of each match, because
Fundos.NET can search by name but never returns a CNPJ. After you pick, it offers to set a ticker.

`add` writes the watch list and returns; it names the fund and the entities it covers, and the
next `run` resolves their Fundos.NET ids. `run --dry-run` does that straight away, and nothing else.

Real-estate funds (FII) and FIAGRO can be registered.

| Flag | Effect |
|---|---|
| `--ticker ABCD11` | Your annotation, used as the filename prefix. Left empty, `history sync` fills it from the fund's distribution notice. |
| `--this-entity-only` | Monitor only this entity, not the fund's other classes. |

Re-running `add` on a CNPJ that is already registered updates the fields you own rather than
refusing. To stop following a fund, see [`rm`](#rm-query).

### `list [QUERY]`

Shows registered funds and their resolved entities. With a `QUERY`, only matching ones.

```bash
fii-docs-watcher list
fii-docs-watcher list fund-name
fii-docs-watcher list 08756747
```

The search covers ticker, legal name, Fundos.NET description and CNPJ digits, ignoring accents,
case and punctuation.

The output is a table ordered by ticker, with anything every listed fund agrees on printed once
above it rather than on every row. A fund with several classes gets one row per class.

`CONFIRMED` says whether a downloaded file has already proved that entity's CNPJ, and reads
`not yet` until the first document arrives -- for every fund, however it was registered. Fundos.NET
never returns a CNPJ in a listing, so the link between a CNPJ and a Fundos.NET id stays an inference
until a download's `Content-Disposition` confirms it.

### `rm QUERY`

Stops following a fund and removes it from the watch list.

```bash
fii-docs-watcher rm fund-name                             # pick, then confirm
fii-docs-watcher rm 12982956 --yes                        # no prompt
fii-docs-watcher rm fund-name --yes --delete-documents    # also delete its files
```

`QUERY` searches the same way `list` does. If it matches several funds you are shown a numbered
list; without a terminal, an ambiguous query is an error rather than a guess.

What happens to what it already collected:

| | Default | With `--delete-documents` |
|---|---|---|
| Files in the archive | Left in place; they age out within `retention.days` | Deleted now, and empty date directories are removed |
| Documents discovered but not yet downloaded | Stood down, never fetched | Same |
| Manifest rows | Kept | Kept, marked purged |

Manifest rows are kept either way: they are a record of what the source published while you were
following the fund, and they cost almost nothing.

`--yes` skips the confirmation, which is what you want in a script. The previous watch list is
saved as `funds.yaml.bak`, though that is only one level deep: the next command that writes the file
overwrites it.

#### Removing a fund by editing `funds.yaml`

Deleting a scope's block by hand does the same thing, and the next `run` notices:

- no new documents are discovered for it — discovery only queries entities in the watch list;
- its queued-but-not-yet-downloaded documents are **stood down** (`abandoned`), so they are never
  fetched. Without that they would still be downloaded, because the download queue is built from
  the manifest rather than from the watch list;
- files already in the archive stay, and age out through the retention window as usual;
- its manifest rows stay, as the record of what the source published while you followed it;
- it stops appearing in watermark-gap warnings, which only concern funds you still follow.

The run summary reports what it stood down:

```
stood down        4 queued document(s) whose fund left the watch list
```

A fund that is still in `funds.yaml` but failed to resolve on a given run — say the CVM registry
was unreachable — keeps its queue. Those documents are reported as `deferred` and are picked up on
the next run that resolves the fund, so an outage never costs you a backlog.

### `ticker QUERY`

Sets or clears the ticker on a fund you already registered.

```bash
fii-docs-watcher ticker fund.name                 # pick from matches, then prompt
fii-docs-watcher ticker fund.name --set ABCD11    # non-interactive
fii-docs-watcher ticker fund.name --clear
```

If `QUERY` matches several funds you are shown a numbered list. Without a terminal, `--set` or
`--clear` is required and an ambiguous query is an error rather than a guess.

**Existing files are not renamed.** A filename records the prefix that was true when the document
was downloaded; only future downloads use the new one.

An empty ticker is filled by `history sync` from the fund's own distribution notice. One you set is
never replaced; a disagreement is logged as a warning.

### `status`

Retention window, both discovery windows and which profile sweeps each, document counts by state,
the monitor's listing cursor per fund type, and any entity whose last complete scan predates the
retention frontier — documents in such a gap were published and purged without ever being seen, and
cannot be recovered. Then the structured filings: how many are stored per type, how many wait to
download, and when they were last synced (`history status` has the per-fund detail).

States: `discovered` (queued) · `downloading` (in flight) · `available` (on disk) · `failed` (will
retry) · `skipped` (not a configured format) · `abandoned` (its fund was removed from the watch
list) · `superseded` (a re-filing replaced it; the file is gone, the row records what replaced it) ·
`purged` (aged out; the row is kept, the file is not).

### `doctor`

Checks everything a run depends on: which config file was resolved, both roots writable, staging on
the same filesystem as the archive (or `rename` would not be atomic), the manifest openable, and
both sources reachable. It also prints both discovery windows resolved against today, so what each
profile will ask for is verifiable without spending a sweep to find out. **Run this first on a new
machine.**

### `history sync | report | status`

The structured filings — Rendimentos e Amortizações and the monthly, quarterly and annual
Informes Estruturados — kept as a permanent per-fund history, independent of the retention window.

```bash
fii-docs-watcher history sync                     # fetch what is new, write cards and reports
fii-docs-watcher history sync --max-downloads 20  # spread a long first backfill
fii-docs-watcher history report                   # rebuild the reports, no network
fii-docs-watcher history status                   # what is stored, per fund and type
```

The first sync of a fund backfills `history.months`, newest first; it can take a while and resumes
where it stopped if interrupted. A re-filed or withdrawn filing drops out of the reports.

Each new filing delivered inside the retention window gets a readable `.ficha.pdf` card in its day
directory. `_reports/<fund>/` holds the Informe Mensal evolution: a PDF in the layout of the form
Fundos.NET shows (ANEXO 39-I), with the last six months side by side.

`_reports/Informe-Mensal.csv` holds the whole series of every monitored fund in one long table —
one row per fund, month and form line, with columns such as `ativo`, `competencia`, `numero`,
`item`, `unidade` and `valor`. It is rewritten on every sync, so a re-filing replaces the original.
Load it once with Power Query (`;` separator, UTF-8, Portuguese locale) and filter by `ativo`.

`_reports/Informe-Trimestral.csv` does the same for the fixed lines of the quarterly (ANEXO 39-II),
with the same columns. `base` says which value of a line a row holds (`Contábil` or `Financeiro`,
for instance), and `periodo` says whether it covers the quarter or, for lines F to M in the 2nd and
4th quarters, the semester. The quarterly's property and asset lists are on its card only.

`run` already does a sync after the documents, so this command is for the first backfill or a
manual refresh. Set `history.enabled = false` to keep `run` to the documents alone.

### `reconcile`, `purge`, `audit`

`run` does all three at the right moment; these expose them individually. `reconcile` and `purge`
wait for no run: while one holds the lock they exit with code 3 and change nothing.

- **`reconcile`** — settle anything an interrupted run left behind and sweep orphaned `.part`
  files. A file whose bytes still validate is adopted rather than downloaded again.
- **`purge`** — delete date directories older than the frontier now.
- **`audit`** — scan the global listing for documents whose fund name matches a monitored scope but
  which discovery did not capture. **Detective only:** it never files a document and never fails
  the job. Run by hand it always scans; `audit.frequency` is the sweep's cadence. The sweep already
  adds share classes the CVM registry lists, so a hit usually means a stale Fundos.NET id: delete
  that entity from `funds.yaml` and the next `run` resolves it again.

---

## What lands on disk

```
documents_root/
  _inbox/
    2026-08-14.md                     what arrived today, with links
  _reports/
    Informe-Mensal.csv                every fund's monthly series, one long table
    Informe-Trimestral.csv            every fund's quarterly series, one long table
    ABCD11/ABCD11_Informe-Mensal_evolutivo.pdf
                                      the last six months, in the form's layout
  2026-08-13/
    ABCD11_Informes-Periodicos_1450363_V01.pdf
    ABCD11_Rendimentos_1450370_V01.ficha.pdf
  2026-08-14/
    ABCD11_Informes-Periodicos_1293424_V01.pdf
  .tmp/                               downloads in flight
```

Directories are named for the **delivery date** (`dataEntrega`), not the day you downloaded them.
After the machine has been off for three days, the new documents land in three past directories —
which is why `_inbox/<today>.md` exists: it lists what actually arrived today, wherever it was
filed.

Filenames are `{prefix}_{category}_{id}_V{version}.{ext}`, with the document species inserted after
the category when the source gives one that differs from it. The version is part of the name
because a re-filing can reuse the document id, and without it v2 would overwrite v1. The extension
is decided by the file's actual content, never by what the server claimed.

When a fund re-files a document, only the corrected version is kept: the older file is deleted once
the replacement is safely on disk, and the index lists it under **Superseded versions** at the end
so an entry never disappears without an explanation. The manifest keeps the record either way.

`data_root` holds `funds.yaml` (yours to edit, and the robot writes resolved data back into it),
`manifest.sqlite`, `history.sqlite` (never purged), the two locks and the CVM cache. It is never
meant to be shared.

---

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Clean. |
| `1` | Ran, but something failed in isolation and was skipped. The rest completed. |
| `2` | Invalid configuration or arguments. Nothing ran. |
| `3` | Another instance holds the lock. |

---

## Why runs are slow

Fundos.NET answers in either **~0.3 seconds or ~60 seconds**, with nothing in between, on every
endpoint. That is the source's behaviour, not a bug here, and it is why the read timeout defaults to
120s — a conventional 30s timeout would fail about half of all *successful* requests.

So a run covering several entities taking minutes is normal. Every step logs as it happens, so you
can tell a slow run from a stuck one. Use `--verbose` for per-request detail.

## Troubleshooting

**"no config file found; using built-in defaults"** — you are writing to `./var/…` relative to the
current directory. Either `cd` to where your `config.toml` lives, or pass `--config`, or set
`$FII_WATCHER_CONFIG`.

**Exit code 3 / "another instance is running"** — a previous run is still going. A run that was
killed hard does not leave a lock behind: the lock is held by the kernel for as long as the process
lives, so it is gone the moment the process is. `watcher.lock` stays in `data_root` as an empty
file between runs; that is not a held lock and there is never a reason to delete it by hand.

**A scope stays `UNRESOLVED`** — run `fii-docs-watcher run --dry-run` and read the log. Common causes: the
CNPJ is not a registered FII in the CVM registry, or the CVM registry could not be downloaded (in
which case already-resolved funds keep working and only new registrations are blocked).

**A `CRITICAL` about CNPJ divergence** — a document arrived whose CNPJ matches no entity of the
scope it was filed under, which means the name → id resolution may have picked the wrong fund. The
document is not archived. Check the entities with `list`, delete the wrong one from `funds.yaml`,
and the next `run` resolves it again.

**Documents appear in `status` as `failed`** — transient failures are retried on later runs, up to
five attempts per document. Persistent ones are usually content that failed validation; run with
`--verbose` to see why.

**Nothing new for days** — normal. Many funds go a week without publishing. `audit` is the check
that would catch documents being missed rather than absent.
