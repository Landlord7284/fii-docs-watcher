"""Learning a fund's B3 ticker from its own distribution notices.

The Rendimentos e Amortizações XML carries `CodNegociacao` (`KNRI11`) beside
`CodISIN`. It is filed by the fund itself every time it pays, which makes it
the one native ticker source in either Fundos.NET or CVM data -- the earlier
conclusion that none existed had looked at the FCA, the open-data CSVs and the
monthly XML, all of which carry only the ISIN.

The ticker remains the user's field, so the rules are conservative:

- an empty ticker is filled, through the same digest-protected funds.yaml save
  as everything else the robot writes;
- a ticker a person wrote is never replaced; a disagreement is a WARNING;
- a fund whose entities report different tickers (a multiclass fund whose
  classes trade separately) is left alone, because the scope has one ticker
  field and picking one class's would mislabel the rest;
- a fund that has never paid a distribution has no notice and stays as it is.

Registration (`add`) deliberately never queries Fundos.NET, and a fund just
added has no Fundos.NET id yet, so the ticker is learned by the first history
sync after the fund is resolved -- not at registration time.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from ..config import Config
from ..errors import YamlConflictError
from ..scope.models import Scope
from ..scope.yaml_store import FundsFile
from . import series
from .store import HistoryRepo

log = logging.getLogger(__name__)


@dataclass
class TickerReport:
    filled: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    ambiguous: list[str] = field(default_factory=list)


def observed_ticker(repo: HistoryRepo, fundosnet_id: int) -> str | None:
    """The ticker on the entity's most recent live distribution notice."""
    rows = [r for r in series.distributions(repo, fundosnet_id) if r.get("ticker")]
    if not rows:
        return None
    return str(rows[-1]["ticker"]).strip().upper() or None


def reconcile(
    repo: HistoryRepo, config: Config, funds_file: FundsFile, scopes: list[Scope]
) -> TickerReport:
    report = TickerReport()
    changed = False
    for scope in scopes:
        observed = {
            ticker
            for entity in scope.entities
            if (ticker := observed_ticker(repo, entity.fundosnet_id))
        }
        if not observed:
            continue
        if len(observed) > 1:
            report.ambiguous.append(f"{scope.label}: {', '.join(sorted(observed))}")
            log.info(
                "entities of one fund report different tickers; leaving the ticker alone",
                extra={"fund": scope.label, "tickers": sorted(observed)},
            )
            continue
        ticker = observed.pop()
        current = (scope.ticker or "").strip()
        if not current:
            if funds_file.fill_ticker(scope, ticker):
                changed = True
                scope.ticker = ticker
                report.filled.append(f"{scope.label} -> {ticker}")
                log.info(
                    "ticker learned from a distribution notice",
                    extra={"cnpj": scope.cnpj, "ticker": ticker},
                )
        elif current.upper() != ticker:
            message = (
                f"{scope.label}: funds.yaml says {current}, the fund's distribution notice "
                f"says {ticker}; keeping yours"
            )
            report.conflicts.append(message)
            log.warning(message, extra={"cnpj": scope.cnpj})

    if changed:
        try:
            funds_file.save(backup=config.paths.funds_backup)
        except YamlConflictError as exc:
            log.warning(str(exc))
            report.conflicts.append(str(exc))
            report.filled.clear()
    return report
