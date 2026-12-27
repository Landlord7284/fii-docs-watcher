# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

`fii-docs-watcher` downloads the documents Brazilian real-estate funds (FII) and FIAGRO publish on Fundos.NET. It has two pipelines:

- **Pipeline A**, the archive: documents filed daily into per-day directories for human reading, over a sliding N-day window.
- **Pipeline B**, `src/fii_docs_watcher/history/`: a permanent history of the four structured XML filings, with cards and reports.

Out of scope: parsing document contents in Pipeline A; long-term preservation of A's documents; any external dependency for B3 tickers.

Python 3.12+. Dependencies: `httpx`; `ruamel.yaml` (PyYAML cannot keep comments through a rewrite, §3.6); `tzdata` (`clock` resolves a zone at import, and a minimal image without the IANA database would crash before any error handling); `fpdf2` for Pipeline B's PDFs (pure Python, so the slim image needs no system fonts or rendering libraries). Everything else is standard library.

```bash
python -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/pytest                        # unit + contract + integration; live tests deselected
.venv/bin/pytest -m live                # re-measure the real source (slow; needs network)
.venv/bin/ruff check src tests docker
```

When trying the CLI by hand, clear `FII_WATCHER_*` from the environment first: it overrides `--config`, so a shell that exports the real roots makes a disposable configuration write to the real archive.

## Documentation

| File | Role |
|---|---|
| `CLAUDE.md` | conventions, architecture, invariants, measurements of the source; each rule once |
| `arquitetura-fii-monitor-pipeline-a-rev4.md` | the specification of Pipeline A (pt-BR); `§` below points into it |
| `README.md` | the front page |
| `USAGE.md` | every command and setting, and the container; keep it in step with the CLI |
| `CHANGELOG.md` | what each release changes for whoever runs it, incompatibilities and upgrade steps included; never a copy of the commit log |

`README.md` and `USAGE.md` say what to do, without design rationale. User-facing text never says "Pipeline A/B"; the reader knows "the archive" and "the structured filings".

The specification defines *what* and *why*, never *how*:

- Requirements marked **Invariante** cannot be violated. A divergence must be stated and justified here, never silent.
- §10 leaves to the implementer: language and runtime, modules, libraries, scheduling and packaging, logging, CLI framework, tests, concurrency within the rate limits, exact schema and migrations, and the `_inbox` format.
- §2 is empirically verified behavior: observed fact, from a source with no API contract that can change without notice.
- §9 lists what was unverified when it was written; the answers are under "Measurements of the source".

**Stated deviations**, each explained in its section: FIAGRO beside FII (§2.1, §4.1); only the live version kept (§1, §2.4); registry join for class expansion (§3.2); `[source].timezone` configurable (§5.8); a second writer in `documents_root`; a native ticker source. The monitor's listing gate is an exception the specification itself makes (§4.7 to §4.5).

## Language and naming — strict

**The engine is English; what the reader reads follows the source.** Code, configuration, filenames, schema, logs, comments and documentation are in English. The specification and day-to-day conversation are in Portuguese; that does not carry into the repository.

- Content rendered *for the reader*, inside cards and reports, is in Portuguese: labels, headings, and number and date formats (`1.234,56`, `0,0905%`, `14/12/2026`) follow the Fundos.NET forms, verbatim where a form names the line (`history/forms.py`). This is the standard, not an exception, and never extends to identifiers, filenames, logs or docs.
- Data we do not own keeps its names: Fundos.NET fields and endpoints are quoted verbatim, and `CNPJ` keeps its regulatory name.

Translate the specification's vocabulary, never transliterate it. This mapping is fixed, so that sessions do not invent competing ones; a name missing from it still gets an English one.

| Spec (pt) | Code (en) |
|---|---|
| `raiz_dados` / `raiz_documentos` | `data_root` / `documents_root` |
| `escopo` / `entidades` | `scope` / `entities` |
| `descoberto` → `baixando` → `disponivel` | `discovered` → `downloading` → `available` |
| `falha` / `purgado` | `failed` / `purged` |
| `substituido` (beyond the spec's five states) | `superseded` |
| `fundos.yaml` / `manifesto.sqlite` / `robo.lock` / `cache-cvm/` | `funds.yaml` / `manifest.sqlite` / `watcher.lock` / `cvm-cache/` |
| tables `documentos` / `tentativas_download` / `sync_estado` | `documents` / `download_attempts` / `sync_state` |
| `id_documento` / `versao` / `id_fundosnet` | `document_id` / `version` / `fundosnet_id` |
| `data_entrega` / `data_referencia` / `formato_data_referencia` | `delivery_date` / `reference_date` / `reference_date_format` |
| `estado_local` / `hash_conteudo` / `data_purga` / `visto_em` | `local_state` / `content_hash` / `purged_at` / `seen_at` |
| `denominacao_social` / `codigo_cvm` / `situacao_cvm` | `legal_name` / `cvm_code` / `cvm_status` |
| `expansao: parcial` | `expansion: partial` |
| `{prefixo_entidade}` in filenames | `{entity_prefix}` |

## CLI

Commands: `run [--monitor] [--dry-run]`, `status`, `list [QUERY]`, `add QUERY`, `rm QUERY`, `ticker QUERY`; `doctor`, `history sync [--max-downloads N] | report | status`, `audit`, `reconcile`, `purge`. The sibling project `co-docs-watcher` uses the same grammar; keep them alike where the domain allows.

- **Exit codes:** `0` clean, or cancelled by the person; `1` ran with isolated failures; `2` bad configuration or arguments, an unsettled query included; `3` another instance holds the lock. No subcommand prints the help and exits `2`, and so does a bare `history`.
- **An exact identifier outranks part of a name** in `list`, `rm` and `ticker` (`cli._find`): the ticker, or the scope's own CNPJ, whole or its 8-digit root. A class's CNPJ is not its fund's identifier.
- **Part of a name never acts by itself.** `rm` and `ticker` have a person choose or confirm, even with `--yes`, and refuse without a terminal; `add` by name also needs a terminal. Otherwise `rm renda --yes` removes whichever fund still shares the word once the intended one is gone.
- **`add` reads digits and CNPJ punctuation as a CNPJ, anything else as a name**; `--cnpj` and `--name` force one. An impossible CNPJ is refused (none of the registry's 2,719 failed the check digits on 2026-12-27); a valid one the registry lacks is registered with a warning, because the snapshot is a daily file.
- **Repeating `add` changes only the options given.** An omitted option is not a request to clear it.
- **`add` never queries Fundos.NET**; the next `run` resolves the ids, and `run --dry-run` does only that. There is no `resolve` command.
- A query error is a plain `error:` line on stderr that says how to fix it, never a log record.
- A person is present only when stdin *and* stdout are terminals (`cli._has_a_human`).
- `run --monitor` is a **profile, never a number**: retuning a window is a configuration edit, not a crontab edit.
- A manual `audit` ignores `[audit].frequency` (`force=True`); the cadence is the sweep's.
- `doctor` and `status` print both discovery windows and the profile that sweeps each.

## Configuration

The file is discovered: `--config` → `$FII_WATCHER_CONFIG` → `./config.toml` → `./fii-docs-watcher.toml` → `~/.config/fii-docs-watcher/config.toml` → built-in defaults. `--config` works before or after the subcommand. Falling through to the defaults logs a warning on purpose: they point at `./var/…`, possibly not the archive intended.

- **One configuration surface.** `config.toml`, plus targeted `FII_WATCHER_<SECTION>_<KEY>` overrides.
- **`[source].timezone` is the only declaration of a zone**, and the one key in `config.ENV_IMMUTABLE`: `FII_WATCHER_SOURCE_TIMEZONE` is refused, because a `.env` is invisible to a native install and two deployments of one archive would file a document under different dates.
- **Do not lower `[source].read_timeout_seconds` below ~90s**: good answers take ~0.3s or ~60.3s, so a 30s timeout fails about half of them.
- `1 <= monitor_days <= days <= retention.days`, refused at load rather than clamped. Above retention, discovery downloads what purge deletes; below it is coverage deliberately traded for frequency.
- **`[download].formats`** defaults to `["pdf"]`. XML is opt-in: it is the same filing in a machine-readable shape that B fetches for itself. A format is declined *before the request* where the listing lets it be predicted; a mispredict is declined after download with a warning. Declined documents are recorded as `skipped`, and `pending_downloads()` re-evaluates them every run, so widening the list needs no rediscovery.

## Invariants

- **Publication identity is `(document_id, version)`**, never the id alone: the key for dedupe, idempotency and the filename. The content hash serves integrity and audit, never dedupe (§2.4).
- **Only a per-entity query with `idFundo` files a document**, never a match on `descricaoFundo`. The listing returns `cnpjFundo` and `idFundo` as `null` even when filtering by `idFundo`, so routing by text fails silently (§2.3, §4.1). The global listing serves two things: the audit, which only raises alerts (§4.5), and the monitor's gate, which only chooses which per-entity queries to spend (§4.7).
- **Every sweep queries its whole window** `[today - (N-1), today]` per entity; there is no incremental interval. The watermark records completed progress and raises alerts, and is never an input to the interval (§4.2, §4.3). Both profiles' windows end on the same `today`; purge, the inbox and the frontier always keep the retention window.
- **`N` counts dates including today**: `first_retained_date = today - (N-1)`, one frontier for purge, the query window and the inbox (§5.6).
- **Rediscovery updates mutable fields and never re-downloads.** `status` in the manifest means "last state observed inside the retention window" (§4.2).
- **The response decides the stored extension**: content signature (decisive) > `Content-Disposition` > `Content-Type`. The "Estruturado" heuristic is for early routing only (§2.5).
- **Validate content; a successful parse is not enough.** PDF by `%PDF-`; XML by a plausible root; reject an `html` root and error pages even when well-formed; external entities disabled; response size capped; unrecognized content is a noisy failure, never written. HTTP 200 with an HTML error body really happens (§2.5, §8).
- **Two roots.** `data_root` is private (watch list, databases, locks, CVM cache) and must be on a local filesystem: SQLite and `flock` are unreliable over SMB/NFS. `documents_root` is the shareable archive. Partial downloads go under `documents_root/.tmp/`, so `rename` stays atomic within one filesystem (§5.1).
- **Date directories are `yyyy-mm-dd`, zero-padded, keyed on `dataEntrega`**, not on the download date. Purge and people rely on lexicographic order being chronological (§5.2).
- **The run lock is `flock`, not a pidfile.** The kernel releases it when the holder dies; a pidfile can name a reused PID, near-certain in a container where the run is PID 1, and block every later run. The JSON inside is diagnostic only, and the file stays on release because unlinking a flocked file is racy.
- **Manual commands that change the manifest or the archive take the run lock** (`reconcile`, `purge`, `rm`; `cli._manifest(exclusive=True)`): a document mid-download looks like one a crash left. `rm` takes it only after its confirmation, so a person thinking never blocks a scheduled run.
- **State machine** `discovered → downloading → available`, reconciled at startup. Filesystem and SQLite are not one transaction, so idempotency rests on the manifest plus reconciliation, never on a file existing (§5.5).
- **`funds.yaml` writes are protected**: temp file + `rename`, and the on-disk hash compared with what was loaded. If it changed, keep the human's edit and record a visible conflict; `mtime` is insufficient. Comments survive. CNPJ stays a string, or YAML eats the leading zero (§3.6).
- **Time is the source's, never the host's**: "today", directories, frontier, index, watermark and log timestamps. `logging_setup` overrides `formatTime` because the default uses libc `localtime`. Deviation from §5.8, which fixes the zone: it is `[source].timezone`, default `America/Sao_Paulo`, configurable so that another zone can be reproduced and tested. `config.load()` installs it once with `clock.set_timezone()`, and an unknown name refuses to start. Read it with `clock.source_tz()`; importing the zone by value binds the default. Tests of this must call `time.tzset()` under a hostile `TZ`, or they pass vacuously (`test_scheduler.py`, `test_logging.py`).
- **Portability** (§7). Nothing in the package depends on Docker, systemd, cron or any orchestrator; running once from a shell with a config file must work, and any daemon mode is built on top of one-shot. No hardcoded paths, CNPJs or preferences. Logs go to stdout/stderr by default. No credentials: the source is public.
- **An isolated failure never kills the batch.** A bad scope, entity or document is recorded and skipped. `WARNING` is transient, `ERROR` needs a person, `CRITICAL` means the source contract likely changed or a CNPJ diverged (§8).
- **A and B share only the downloader** (`FnetClient`, `listing.scan`, `download.fetch`). B never reads a file A wrote nor touches `manifest.sqlite`, and A's purge never depends on B (§1).

## Pipeline A

### Fund categories

`cvm.registry.SERVABLE_FAMILIES` maps a CVM family to the ordered Fundos.NET types that can serve it: `FII → (1,)`, `FIAGRO → (11, 1)`. Another category is a row in that table. Measured on 2026-08-15 and deliberately left off: `2` FIDC, `3` ETF, `4` ETF RF, `7` Fundo Setorial, `10` FIP.

- **The fund type is discovered per entity, never assumed**: probed once through `listarFundos` and cached as `Entity.fnet_fund_type`. The family does not decide it: a FIAGRO-Imobiliário is typed `FII` and served under 1, an agro-only FIAGRO answers only under 11, and 72 CNPJs have rows in both families. A wrong type returns an **empty result, not an error**.
- `listing.scan()`, `listing.probe()` and `funds.search()` take `fund_type`, defaulting to `FUND_TYPE_FII` for entities written before the field existed.
- The global audit runs one scan per distinct type in the watch list.
- A CNPJ is indexed to **every** registry row that carries it, so class expansion and candidate types come from all its registrations.
- Downgrading is unsafe: an older build ignores the type and silently finds nothing for a FIAGRO.
- **Family matching is exact.** `Tipo_Classe` reads `Classes de Cotas de Fundos <FAMILY>`, and `FII` is a prefix of `FIIM` (index funds). Parse it with `class_family()`.

### The CVM registry

One ZIP, `https://dados.cvm.gov.br/dados/FI/CAD/DADOS/registro_fundo_classe.zip` (~6.7 MB, refreshed daily), with `registro_fundo.csv`, `registro_classe.csv` and `registro_subclasse.csv`, latin-1, `;`-delimited. It has no ticker column.

**Deviation from §3.2**, which prefers expanding classes through `listarFundos`: expansion uses the structural join on `ID_Registro_Fundo`. The ZIP is needed anyway for CNPJ → legal name, and the join avoids name matching and the duplicate ids below. `listarFundos` remains the only source of `fundosnet_id`. One fund has its classes registered twice under the same CNPJ and name, so expansion deduplicates on `(cnpj, legal_name)`.

### Two run profiles

`run` is the daily sweep, `run --monitor` the frequent profile. They differ in five things and nothing else:

1. the window, chosen once by `config.sweep_days(monitor=)`, so no `if monitor:` exists below `run.execute`;
2. discovery: `discover.run` queries every entity, `discover.run_monitor` goes through the listing gate;
3. the audit, which the monitor declines: it is the costliest request of a run, and `audit.should_run` is calendar-driven, so every firing would pay it;
4. Pipeline B, which only the sweep runs;
5. the new-class check, `run.sync_scopes(extend=)`: every resolved scope is compared with the cached registry and only missing entities are resolved (`resolver.extend_scope`): a class created later, one that failed to resolve, or one a person deleted from `funds.yaml` because its id went stale, the remedy the audit and the CNPJ-divergence `CRITICAL` name. An entity that never resolves costs a name search every time, so only the sweep pays. A failure keeps the scope on what it had.

**A sweep that does not reach the retention frontier may not advance the watermark**, and that is derived from the windows (`window.first <= retention.first`), never from the flag. Recording unasked days as covered would keep the only gap alarm permanently green. Hence, without the daily sweep, `check_watermarks` warns on every run.

### The monitor's listing gate (§4.7)

*The listing gates which per-entity queries the monitor spends; it never routes a document.* Narrowing the window alone saves nothing, since one request covers any window: per-entity discovery costs `entities × firings`, and splitting it by day costs more. The gate costs ~1 request per firing, plus one per fund that filed.

- Per fund type, `listing.scan_newest` reads the listing newest-first (`o[0][dataEntrega]=desc`) and stops at the first row below that type's `listing_cursor`. Rows tied at the cursor minute are kept: dedup is on `(id, versao)`, never the timestamp.
- New rows are folded and matched **exactly** against the monitored spellings *of that fund type* (`pipeline/watchlist.py`). Each match triggers the normal `discover_entity`, and only that enters the manifest.
- An early-stopped read cannot check identities against `recordsFiltered`, so it validates order instead: non-increasing `dataEntrega`, no repeated identity, stable `recordsFiltered`. Any violation aborts with the cursor frozen. An order violation is `CRITICAL` and exits 1; a `recordsFiltered` drift is legitimate re-filing shrinkage and only a warning.
- The cursor advances only when the read was complete **and** every gated per-entity discovery was too; an exception or a short scan freezes it, or the omitted documents would be left to the sweep alone. Individual malformed rows never hold it back.
- Losing the cursor is harmless: the fallback is one full read of the monitor window. A failed read gates nothing and **never falls back to per-entity discovery**.
- **The sweep absorbs every gate miss** (a rename, a new class, an unlearned spelling, an empty `descricaoFundo`): latency, never a lost document. So the scheduler refuses `MONITOR_ENABLED=true` with `SWEEP_ENABLED=false` (exit 2).
- Per-entity discovery refreshes `fnet_fund_description` from the newest row and saves it to `funds.yaml`; a rename never written back would blind the gate for that fund.

### A fund that leaves the watch list

`fetch` builds its queue from the manifest, not from the scopes, so leaving the list must also stop the backlog:

- `rm` calls `abandon_pending()` for its entities, and `forget_entities()` to drop their `sync_state`;
- `run.execute` calls `abandon_pending_outside(configured_ids)` for a scope edited out by hand, with the ids of **all** configured scopes, resolved or not, so a fund that merely failed to resolve keeps its queue;
- `fetch.run` defers a pending document whose entity is not among its scopes. This is correctness: `fetch_one` can only run the §3.3 CNPJ check when it knows the entity.

Archived files age out normally; `rm --delete-documents` removes A's documents at once, not B's cards or reports. `stale_watermarks()` takes an entity filter, or a removed fund would warn about a gap forever.

### Only the live version is kept

**Deviation from §1 and §2.4**, which leave the correlation of a re-filing *under a different id* outside Pipeline A and keep the superseded file: in a reading queue, a corrected copy beside the original is noise. `pipeline/supersede.py` applies both rules over the retention window:

- **R1**: same `document_id`, strictly higher `version`. Separate because a re-filing may correct the *reference date*, which moves it out of R2's group.
- **R2**: same entity, `category`, `doc_type`, `species` and `reference_date`, strictly higher `version`. It catches the observed shape: `HGBS11_Relatorios_1295651_V01.pdf` replaced by `HGBS11_Relatorios_1295810_V02.pdf`.

**R2's safety is the strictly higher version, not the key**: two distinct Fatos Relevantes of one day both arrive as `V01` and never correlate. It also requires a non-empty `reference_date`. `correlate()` is pure, and `tests/unit/test_supersede.py` pins the rules.

- `detect` runs *before* fetching and cancels a loser never downloaded. `sweep` runs *after* and deletes a loser's file **only once its winner is `available`**: one readable copy beats none.
- `superseded` is distinct from `purged`, which means only "aged past the frontier". The row is never deleted; `superseded_by_id` and `superseded_by_version` record the replacement.
- The inbox lists live versions, then `## Superseded versions` without links. **Every in-window index is regenerated each run**, because Monday's document can be superseded on Wednesday. A past index is only rewritten, never invented.

**The manifest rebuilds, never migrates.** `manifest/schema.sql` is the single definition; an older `PRAGMA user_version` is deleted (with `-wal`/`-shm`) and recreated with a WARNING. It is sliding-window state the next runs re-derive: a rebuild costs one window of re-work and a passing staleness warning, never a file. A *newer* version is refused.

## Pipeline B — structured filings

Rendimentos e Amortizações, and the Informes Mensal, Trimestral and Anual Estruturado: §1's Pipeline B, widened from the monthly report. Fundos.NET XML is the **only** source. CVM open data (`dados.cvm.gov.br/dados/FII/DOC/INF_*`) was declined: it would only shorten a one-time backfill, at the cost of a second mapping, a precedence rule, and rows with no `document_id` or raw XML. It could return as an optional bulk importer.

### Storage and sync

- **`history.sqlite` is permanent and migrates forward** (`store.MIGRATIONS`); a newer version is refused. Never apply the manifest's rebuild rule here: only a re-backfill could restore it.
- **Lossless first, curated second.** Raw XML is kept forever, and `facts` holds every leaf *and attribute* (`path@attr`): the 2026 layout moved the holder total into `<Cotistas total="…">` and nil'd the per-class children. Curated tables are rebuilt from the stored bytes when `parse.PARSER_VERSION` changes, and hold **live filings only**. A missing tag is NULL, never 0.
- **Sync** backfills `[today − depth, today]` once (`history_months:` on the scope, else `[history].months`, default 24), then rescans `[history].revalidate_months` (default 6). Downloads run **newest first**, committed one at a time, so an interrupted or `--max-downloads`-capped sync resumes and has already produced what a reader looks at first. Inactive, cancelled and superseded filings are never fetched.
- **Re-filings**, measured on KNRI11: a new id at `versao` 2, while the original stays listed as `Inativo com visualização`; a withdrawal is `Cancelado`. `descricaoStatus` maps to `source_state`, and R1/R2 from `pipeline/supersede.py` (generic over `Publication`) correlate them. Its 31/12/2025 quarterly was re-filed six months later, hence the rescan.
- **The order in `history/job.py` is load-bearing**: sync → tickers → cards → retire → reports. Cards follow every download, to compare with months fetched in the same backfill, and follow the ticker, which is in their filename.

### When it runs

B rides the sweep, so one schedule serves a host crontab and the container alike. `cli.cmd_run` calls `history.job.execute_sync` after `run.execute` returns, never inside `watcher.lock` (a first backfill takes most of an hour), when `[history].enabled` (default true). Never under `--monitor`, since each sync rescans months per fund; never on `--dry-run` or an interrupted sweep. It lives in the CLI because `history.job` imports from `run`.

B is isolated, with its own `history.lock`: an exception is logged and makes the exit code `1`; a held lock is only a warning; the final code is the worse of A's and B's.

### Distribution notices

Two layouts, measured on RBIR11. Since 2023, each security is a `<Provento>` (with `CodISIN`/`CodNegociacao`) holding `<Rendimento>` and `<Amortizacao tipo="Parcial|Total">`, both valued in `ValorProvento`. Before, the events sit directly under `<InformeRendimentos>`, valued in `ValorProventoCota`, with the year in a separate `Ano`, and an empty `<Amortizacao tipo=""/>` means none.

**Income and amortisation are never summed together**: one is yield, the other capital returned. The card keeps separate trailing sums and tables, and shows an amortisation's `tipo` where income shows its tax exemption.

**The ticker has one native source**, `CodNegociacao` in these notices, reversing in part the earlier conclusion that there was none: the FCA, the Open Data Portal CSVs and the monthly XML carry only the ISIN, and the CVM registry neither. An empty scope ticker is filled through the protected `funds.yaml` save; one a person wrote is never replaced (a disagreement is a WARNING); a fund whose classes report different tickers is left alone; a fund that never paid keeps what a person gave it. The first `history sync` after resolution learns it.

### Reports and cards

**One report per filing type, never one mixing cadences.**

- **Informe Mensal.** `history/forms.py` reproduces ANEXO 39-I line by line (number, label, XML path), and `history/evolution.py` reads it from `facts`, not from the ~20-column curated table, which still picks the filing that stands for a competence. A blank cell is "not informed"; an em dash is "the field did not exist in that layout". A `legacy` line (`CedulasDebentures`, `Mandato`) appears only when some filing has it; an unmapped body field is shown under its XML path. The PDF is per fund, landscape, the latest six competences.
- **Longer periods are the CSV's job**: **one** `_reports/Informe-Mensal.csv` for every monitored fund, in **long** form (fund × competence × reported line; `evolution.LONG_COLUMNS`), for Power Query. It is rewritten whole, never appended, so a re-filing replaces the original's rows. Empty lines are omitted; `valor` has a decimal comma, percentages in percent, dates ISO, `;`, UTF-8 with BOM, CNPJ masked. New columns go last (as `base` and `periodo` did: `mês` / `trimestre` / `semestre`), so existing queries keep working. The annual follows the same shape when added.
- **The Informe Trimestral has no evolution PDF, by decision.** `forms.QUARTERLY` maps only ANEXO 39-II's fixed lines (lease maturities, indices, liquidity, the result A..E, the distribution F..M) into `_reports/Informe-Trimestral.csv`. A statement line carries `@contabil` and `@financeiro`, and a lease line two percentages, through `Section.columns`.
- **The position lists are not a series** (properties and tenants, land, CRI and other financial assets, acquisitions, disposals, guaranteed yield): names are free text, repeated, and rewritten between filings (one fund went from 87 to 158 property rows with names changed). `history/quarterly.py` draws them on the card as a snapshot, from the raw XML, because flattened `facts` lose which tenant belongs to which property. Never compare them across quarters. `forms.QUARTERLY_POSITIONS` keeps them out of "unmapped".
- **F..M accumulate the semester in the 2nd and 4th quarters**; A..E are always the quarter (one fund's 2025 Q2: E = 36.7 mi, F = 72.1 mi). Values stay as declared, `periodo` says what they cover, and no change is computed between periods that accumulate differently.
- Quarters are keyed on the closing *month* of `reference_date`: not the day (a filing closed on 2023-12-29), nor `Competencia`, which is `trimestre/ano` and inconsistently padded.
- **Cards use the routine that draws the evolution.** The monthly is portrait, beside the month before, with `Var. m/m (%)` (p.p. on percentages). The quarterly is **the filing alone**, by decision (`FormSpec.card_compares`): its series is the CSV's job. It is landscape, for contábil and financeiro side by side; its F..M title says whether it accumulates the quarter or the semester; the position lists and free-text items follow.

**Deviation: `documents_root` has a second writer.** B writes `<entity_prefix>_<Type>_<id>_V<NN>.ficha.pdf` into the delivery-date directory, atomically through `.tmp/`, only for dates inside the retention window (a backfill never recreates a purged day), and deletes the card of a filing that stops being live. A's purge removes cards with their day; `_reports/` is in `purge.PROTECTED_NAMES`; A's inbox lists `*.ficha.pdf` by **name only**, never reading the content.

## Container

`Dockerfile`, `compose.yaml`, `.env.example` and `docker/` package the one-shot CLI as an image that `.github/workflows/docker-publish.yml` publishes to GHCR. Nothing in the package knows about them.

- `config.toml` is the configuration here too, mounted at `/config/config.toml`. `.env` holds only what has no TOML counterpart: `IMAGE_TAG`, `DOCUMENTS_PATH`, `DATA_PATH`, `PUID`/`PGID`, the schedules and their flags, `RUN_ON_START`. Do not grow `.env.example` into a second copy of the settings; they would drift.
- `DATA_PATH` is a bind mount, not a named volume, so a local filesystem (§5.1) is the operator's to provide; say so wherever the variable is documented.
- The image pins `FII_WATCHER_PATHS_DATA_ROOT=/data` and `FII_WATCHER_PATHS_DOCUMENTS_ROOT=/documents`, making those keys inert in a mounted file. An unedited example would otherwise write the archive into the container's own layer and lose it on the next recreate.
- `docker/scheduler.py` lives **outside** the package (§7). It spawns only `run` or `run --monitor` as a child process, so a crash cannot kill the loop, and each minute tests its 5-field cron expressions in `clock.source_tz()`, never `TZ`. `tests/unit/test_scheduler.py` loads it by path.
- It is driven by `MONITOR_SCHEDULE`/`MONITOR_ENABLED`, `SWEEP_SCHEDULE`/`SWEEP_ENABLED` and `RUN_ON_START`, whose default is `sweep`: a start follows downtime, a gap the monitor cannot see.
- The loop is serial: a firing that lands mid-run is skipped, not queued, so the profiles never contend for the lock. When both match a minute the sweep wins, being the superset.
- `RUN_SCHEDULE` and `RUN_ON_START=true|false` are retired spellings, read as `SWEEP_SCHEDULE` and `sweep|none` with a warning: a running deployment must not be silently rescheduled.

## The source

Host `fnet.bmfbovespa.com.br`. `idTipoFundo` / `tipoFundo` select the category. No endpoint required a captcha or a session (§2.1). It is a UI endpoint, not a contracted API: rate-limit, back off exponentially, send an identifiable `User-Agent`, and re-verify rather than trust (§8).

| Endpoint | Use |
|---|---|
| `listarFundos` | name → internal `id` |
| `listarTodasCategoriaPorTipoFundo` | category vocabulary |
| `pesquisarGerenciadorDocumentosDados` | document listing (DataTables-style paging) |
| `downloadDocumento` | fetch the file (PDF **or** XML from the same endpoint) |

Verified traps (§2.2, §2.3, §2.6):

- `dataInicial`/`dataFinal` filter on `dataEntrega`, not `dataReferencia`; both ends are inclusive.
- Omitting `idFundo` returns every fund; `idFundo=0` returns **nothing**, being a nonexistent id.
- The `cnpj` filter is silently ignored by this search.
- `cnpjFundo`, `idFundo` and `nomeAdministrador` are `null` on every row, and `codSegNegociacao` universally, so the listing has no ticker either.
- `nomePregao` is often empty, and an internal alias, **not** the B3 ticker.
- `arquivoEstruturado` arrives as `" "` even for XML; not a usable flag.
- `tipoDocumento` is inconsistent (code, text or empty, sometimes with stray spaces); for assemblies the meaning is in `especieDocumento`.
- `dataReferencia` has three formats, told apart by `formatoDataReferencia` (2 = month/year, 3 = date, 4 = date with time), and can be in the future.
- `formatoDataReferencia` is a **string**, while `versao` is an **int**.
- `fundoOuClasse` is overwhelmingly `Classe` (199 vs 7 on a sample day): the entity model is the common path.
- `Content-Disposition` is the only place the emitting entity's CNPJ appears. Parsing it is **best-effort**: on failure, log visibly and use the CNPJ that originated the query; never halt.

### Measurements of the source

A measurement is a reading of its own moment: record a new one beside the old, with its date, never over it, and size for the peak. §9's questions were answered on 2026-08-14 and are pinned by `tests/contract/`; re-measure with `pytest -m live`.

**§9.5 — pagination silently loses rows, and `recordsFiltered` does not catch it.** The finding that matters most. A full day at `l=50` without a sort returned 217 rows for a `recordsFiltered` of 217, but only **175 distinct ids**: 42 rows (19%) skipped, masked one-for-one by duplicates. `o[0][id]` and `o[0][0]` are ignored; **`o[0][dataEntrega]=asc`** pages cleanly (217/217). Therefore every listing request sorts by `dataEntrega` (ascending; the monitor's read descending), which is not configurable, and coverage is asserted on **distinct `(id, versao)` vs `recordsFiltered`**, never on row count.

**Descending order**, measured on 2026-08-27 for `tipoFundo=1`, delivery dates 24–27/08, `recordsFiltered` 333 (exactly the sum of its days):

| Read | Collected | Distinct | Pages | Order |
|---|---|---|---|---|
| `asc`, `l=200` | 333 | 333 | 2 | non-decreasing |
| `asc`, `l=50` | 333 | 333 | 7 | not checked |
| `desc`, `l=50` | 333 | 333 | 7 | non-increasing, same set |

Live tests cover the descending read past 200 rows at `l=200`, and for type 11.

**Volume**, market-wide: ~540 documents/day (2026-08-14; 1,616 over 12–14/08). For `tipoFundo=1`, read on 2026-08-27: 102 on Mon 24/08, 81 on Tue 25/08, 73 on Wed 26/08, 77 on Thu 27/08, none at the weekend. It is seasonal: month-ends carry the income announcements, and a filing deadline concentrates a month of one type into an afternoon.

**§9.2 — `l` is honoured to 200; `l>=250` returns HTTP 500** even when politely spaced: a real ceiling, not rate limiting. The endpoint never truncates silently.

**A small page length is not a cheap query.** `scan()` pages until the window is covered, so `page_length=1` costs one request per document (74 for KINEA RENDA), each able to stall ~60s, and the lot is retried if coverage falls short. To learn whether an id exists and its name, use `listing.probe()`: exactly one request, with the total from `recordsFiltered`.

**Latency is bimodal**: successful responses take ~0.3s or ~60.3s, nothing between.

**§9.3 — `listarFundos` exposes classes**, each with its own id (`URBANITY CORPORATE` → 25256, `CLASSE A` 25257, `CLASSE B` 25258). It pages at **20 results** with a `more` flag, and **one name can map to several ids** (`CLASSE A DE COTAS DO VBI ULIVING MULTICLASSE` → 1054 *and* 20524), so a candidate is never chosen on a name match alone.

**§9.1 — the listing keeps only the live version** when a re-filing reuses the id: v2 is returned and v1 disappears. A structured filing re-filed under a new id behaves differently (see "Storage and sync").

**§9.4 — `Content-Disposition`** is `{cnpj14}-{SIGLA}{ddMMyyyy}V{NN}-{id9}.{ext}`. For a monoclass fund the CNPJ is the fund's (§2.7).

**§9.7 — cost is not a concern.** A monoclass scope costs 1–2 requests per run; the ~60s stalls dominate.

**Still open:**

- whether a genuinely multiclass fund's documents carry the fund's or the class's CNPJ; §3.3's rule, comparing with the **queried entity's**, handles either;
- the volume on a month-end day, and the pages a monitor firing then reads;
- how often `recordsFiltered` for a fixed past window shrinks during a day (the read aborts safely on a drift);
- how often `descricaoFundo` diverges from the spelling stored in `funds.yaml` (§9.6).
