# fii-docs-watcher

A reading queue for the documents that Brazilian real-estate funds (FII) and FIAGRO publish on
[Fundos.NET](https://fnet.bmfbovespa.com.br). It follows a list of funds, downloads what they
deliver, files it by delivery date, and writes a daily index.

```
documents_root/
├── _inbox/2026-08-14.md       # what arrived that day
├── _reports/                  # each fund's figures over time
└── 2026-08-14/
    └── HGBS11_Informes-Periodicos_1293424_V01.pdf
```

- Funds are added by CNPJ or name, and their share classes are followed too.
- Documents older than the retention window (7 days by default) are deleted.
- When a fund re-files a document, only the new version is kept.
- The structured filings (distributions and the monthly, quarterly and annual Informes) are kept
  permanently, as readable cards, a per-fund evolution PDF and CSVs for a spreadsheet.

## Install

Python 3.12 or newer.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e .
cp config.example.toml config.toml
```

Set `paths.data_root`, on a local disk, and `paths.documents_root` in `config.toml`.

## Use

```bash
fii-docs-watcher doctor                # check the configuration and both sources
fii-docs-watcher add 08.431.747/0001-06 --ticker HGBS11
fii-docs-watcher add "kinea renda"     # or search by name
fii-docs-watcher run                   # one complete pass
fii-docs-watcher status                # what the archive holds
```

`--ticker` is optional. Left out, `run` fills it in from the fund's own distribution notice, once it
has one. A ticker you set is never replaced; if the notice disagrees, you get a warning.

Schedule `run` once a day and, for documents sooner, `run --monitor` every hour beside it.

## Docker

```bash
cp config.example.toml config.toml     # the settings
cp .env.example .env                   # host paths, owner, schedules
docker compose up -d
```

The container runs both profiles on its own. Any other command:

```bash
docker compose run --rm watcher doctor
```

## Documentation

| File | Contents |
|---|---|
| [USAGE.md](USAGE.md) | every command and setting, the container, troubleshooting |
| [CHANGELOG.md](CHANGELOG.md) | what changes in each release, and how to upgrade |
| [CLAUDE.md](CLAUDE.md) | conventions, architecture and invariants |
| [Architecture](arquitetura-fii-monitor-pipeline-a-rev4.md) | the specification (pt-BR) |

## Development

```bash
pip install -e ".[dev]"
pytest                    # unit, contract, integration
pytest -m live            # re-measures the real source; slow, needs network
ruff check src tests docker
```

## License

MIT — see [LICENSE](LICENSE).
