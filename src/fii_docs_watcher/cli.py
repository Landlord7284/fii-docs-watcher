"""Command line interface.

`run` is the whole job and the only command a scheduler needs. The others exist
because registering a fund, inspecting what was resolved and checking the
environment are things a person does interactively, and forcing them through a
full run would be both slow and confusing.

A query is matched as an exact identifier first (ticker, CNPJ) and as part of a
name only when no identifier fits. FII names collide constantly, so part of a
name never acts on its own: a person chooses or confirms, and without a terminal
it is refused with the identifiers to use instead. Hand-editing funds.yaml
accepts a CNPJ only, for the same reason.

A query that cannot be settled is an answer to whoever typed it, not an event of
the archive: it is a plain `error:` line on stderr, never a log record.
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import re
import shutil
import sys
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from . import __version__
from .clock import RetentionWindow, retention_window, to_dir_name, today
from .config import CONFIG_SEARCH_PATH, Config, describe_source, load
from .cvm.registry import (
    RegistryCache,
    RegistryEntity,
    RegistrySnapshot,
    servable_fund_types,
)
from .errors import ConfigError, LockHeldError, WatcherError
from .fnet.client import FnetClient
from .lock import ProcessLock
from .logging_setup import configure
from .manifest.db import connect
from .manifest.repo import ManifestRepo
from .run import ExitCode, RunReport, execute, prepare_roots
from .scope.cnpj import format_masked, parse_typed, typed_digits
from .scope.models import Scope, ScopeMode
from .scope.yaml_store import FundsFile
from .text import fold_name

if TYPE_CHECKING:
    from .history.job import HistoryReport
    from .history.store import HistoryRepo

Handler = Callable[[Config, argparse.Namespace], int]

log = logging.getLogger(__name__)

# The commands as the help lists them: by how often they are typed.
_COMMAND_GROUPS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "Everyday",
        (
            ("run", "one complete pass (--monitor: the narrower, frequent one)"),
            ("status", "what the archive and the structured filings hold"),
            ("list", "show the registered funds"),
            ("add", "follow a fund"),
            ("rm", "stop following a fund"),
            ("ticker", "set or clear a fund's ticker"),
        ),
    ),
    (
        "Setup and maintenance",
        (
            ("doctor", "check the configuration, the roots and both sources"),
            ("history", "structured filings: sync, report, status"),
            ("audit", "look for documents the sweep did not capture"),
            ("reconcile", "repair what an interrupted run left"),
            ("purge", "delete what aged out of the retention window"),
        ),
    ),
)

_COMMAND_HELP = {name: text for _, commands in _COMMAND_GROUPS for name, text in commands}

_EXAMPLES = """\
Examples:
  fii-docs-watcher add 08.431.747/0001-06 --ticker HGBS11
  fii-docs-watcher add "kinea renda"
  fii-docs-watcher list kinea
  fii-docs-watcher rm HGBS11

Exit codes: 0 clean, 1 isolated failures, 2 invalid configuration or arguments,
3 another run is in progress.

`COMMAND --help` describes one command. Full reference: USAGE.md
"""


def _overview() -> str:
    """What the program is and its commands, which argparse can only list flat."""
    width = max(map(len, _COMMAND_HELP))
    lines = ["Reading queue for FII and FIAGRO documents published on Fundos.NET."]
    for title, commands in _COMMAND_GROUPS:
        lines += ["", f"{title}:"]
        lines += [f"  {name:<{width}}  {text}" for name, text in commands]
    return "\n".join(lines)


def _add_command(
    sub: argparse._SubParsersAction,
    common: argparse.ArgumentParser,
    name: str,
    *,
    handler: Handler | None = None,
    description: str,
    epilog: str = "",
) -> argparse.ArgumentParser:
    # Without a handler of its own, a command only groups others: typed alone it
    # prints its help, which `main` finds through `help_parser`.
    parser = sub.add_parser(
        name,
        description=description,
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[common],
    )
    if handler is None:
        parser.set_defaults(help_parser=parser)
    else:
        parser.set_defaults(handler=handler)
    return parser


def build_parser() -> argparse.ArgumentParser:
    # `--config` is accepted both before and after the subcommand, because
    # writing it after is the more natural order and having that fail is a poor
    # first impression. SUPPRESS on the shared copy is what makes it work: the
    # subparser then leaves the namespace alone when the flag was given earlier,
    # instead of overwriting it with its own default.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "-c",
        "--config",
        type=Path,
        metavar="PATH",
        default=argparse.SUPPRESS,
        help="configuration file; also $FII_WATCHER_CONFIG",
    )
    common.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        default=argparse.SUPPRESS,
        help="log at DEBUG level",
    )

    parser = argparse.ArgumentParser(
        prog="fii-docs-watcher",
        usage="%(prog)s [-h] [--version] [-c PATH] [-v] COMMAND ...",
        description=_overview(),
        epilog=_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[common],
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    # No `set_defaults` here: `parents=` shares Action objects rather than
    # copying them, so setting a default on the parent would overwrite the
    # SUPPRESS sentinel on every subparser too, and the flag would stop working
    # before the subcommand. The fallback is applied after parsing instead.
    sub = parser.add_subparsers(
        dest="command", prog=parser.prog, metavar="COMMAND", help=argparse.SUPPRESS
    )

    def add_command(name: str, **kwargs) -> argparse.ArgumentParser:
        return _add_command(sub, common, name, **kwargs)

    run_cmd = add_command(
        "run",
        handler=cmd_run,
        description=(
            "One complete pass over every registered fund, then exit. The only command a\n"
            "scheduler needs, and safe to repeat.\n\n"
            "Schedule both profiles: `run` once a day, which covers [discovery].days, audits\n"
            "the result and updates the structured filings; and `run --monitor` as often as\n"
            "you like, which covers [discovery].monitor_days and skips those extras.\n\n"
            "Taking minutes is normal: the source answers in about 0.3s or about 60s."
        ),
    )
    # A profile, never a number: a cron line says which profile sweeps, so
    # retuning how many days it covers stays an edit to the config file.
    run_cmd.add_argument(
        "--monitor", action="store_true", help="the frequent profile: narrower and cheaper"
    )
    run_cmd.add_argument(
        "--dry-run",
        action="store_true",
        help="resolve the funds that need it, then stop before discovery",
    )

    add_command(
        "status",
        handler=cmd_status,
        description=(
            "Show the windows, the documents by state, gaps no run covered, and what the\n"
            "structured filings hold (`history status` has it per fund)."
        ),
    )

    list_cmd = add_command(
        "list",
        handler=cmd_list,
        description="Show the registered funds, or only the ones QUERY matches.",
        epilog="Examples:\n  fii-docs-watcher list\n  fii-docs-watcher list HGBS11\n"
        '  fii-docs-watcher list "kinea renda"\n',
    )
    list_cmd.add_argument(
        "query",
        nargs="?",
        metavar="QUERY",
        help="ticker or CNPJ; failing those, part of the name or of the CNPJ",
    )

    add_cmd = add_command(
        "add",
        handler=cmd_add,
        description=(
            "Follow a fund, by CNPJ or by part of its name. When several names match you\n"
            "choose from the list. Repeating it on a registered fund changes only the\n"
            "options given.\n\n"
            "A fund's CNPJ covers its share classes too; a class's CNPJ covers that class."
        ),
        epilog=(
            "Examples:\n"
            "  fii-docs-watcher add 08.431.747/0001-06 --ticker HGBS11\n"
            "  fii-docs-watcher add 08431747000106\n"
            '  fii-docs-watcher add "kinea renda"\n'
        ),
    )
    add_cmd.usage = (
        "%(prog)s [-h] [-c PATH] [-v] [--ticker TICKER] [--this-entity-only]\n"
        "       (QUERY | --cnpj CNPJ | --name TEXT)"
    )
    add_cmd.add_argument(
        "query", nargs="?", metavar="QUERY", help="CNPJ, with or without punctuation, or a name"
    )
    add_cmd.add_argument("--cnpj", metavar="CNPJ", help="read it as a CNPJ only")
    add_cmd.add_argument("--name", metavar="TEXT", help="search names only")
    add_cmd.add_argument("--ticker", metavar="TICKER", help="B3 ticker, the prefix of filenames")
    add_cmd.add_argument(
        "--this-entity-only",
        action="store_true",
        help="follow only this entity, not the fund's other classes",
    )

    rm_cmd = add_command(
        "rm",
        handler=cmd_rm,
        description=(
            "Stop following a fund. Its archived files stay and age out normally unless\n"
            "--delete-documents is given; whatever was still queued is not downloaded.\n\n"
            "The previous list is kept as funds.yaml.bak."
        ),
        epilog=(
            "Examples:\n"
            "  fii-docs-watcher rm HGBS11\n"
            "  fii-docs-watcher rm 08431747 --yes            # no question asked\n"
            '  fii-docs-watcher rm "kinea renda"             # choose or confirm\n'
        ),
    )
    rm_cmd.add_argument(
        "query",
        metavar="QUERY",
        help="ticker or CNPJ; failing those, part of the name, which is always confirmed",
    )
    rm_cmd.add_argument(
        "-y", "--yes", action="store_true", help="do not ask; needs the exact ticker or CNPJ"
    )
    rm_cmd.add_argument(
        "--delete-documents",
        action="store_true",
        help="also delete the fund's downloaded documents now",
    )

    ticker_cmd = add_command(
        "ticker",
        handler=cmd_ticker,
        description=(
            "Set or clear the ticker of a registered fund. Without --set or --clear it asks.\n\n"
            "The ticker is the prefix of the files downloaded from now on; existing files are\n"
            "not renamed. An empty one is filled by `history sync` when the fund reports it."
        ),
        epilog=(
            "Examples:\n"
            "  fii-docs-watcher ticker 12005956 --set KNRI11\n"
            '  fii-docs-watcher ticker "kinea renda"\n'
            "  fii-docs-watcher ticker KNRI11 --clear\n"
        ),
    )
    ticker_cmd.add_argument(
        "query",
        metavar="QUERY",
        help="ticker or CNPJ; failing those, part of the name, which is always confirmed",
    )
    change = ticker_cmd.add_mutually_exclusive_group()
    change.add_argument("--set", metavar="TICKER", help="set this ticker without prompting")
    change.add_argument("--clear", action="store_true", help="remove the ticker")

    add_command(
        "doctor",
        handler=cmd_doctor,
        description=(
            "Check everything a run depends on: which configuration file is in use, both\n"
            "roots, both databases, Fundos.NET and the CVM registry. Run it first on a new\n"
            "machine."
        ),
    )

    history_cmd = add_command(
        "history",
        description=(
            "The structured filings: Rendimentos e Amortizacoes and the Informes Mensal,\n"
            "Trimestral and Anual, kept permanently.\n\n"
            "  sync    download what is new, write cards and reports\n"
            "  report  rewrite the reports from what is stored, without the network\n"
            "  status  what is stored, per fund and filing type\n\n"
            "`run` already does a sync; use this for a first backfill or a manual refresh."
        ),
        epilog=(
            "Examples:\n"
            "  fii-docs-watcher history sync\n"
            "  fii-docs-watcher history sync --max-downloads 20\n"
        ),
    )
    history_cmd.usage = "%(prog)s [-h] [-c PATH] [-v] COMMAND ..."
    history_sub = history_cmd.add_subparsers(
        dest="history_command", prog=history_cmd.prog, metavar="COMMAND", help=argparse.SUPPRESS
    )
    history_sync = _add_command(
        history_sub,
        common,
        "sync",
        handler=cmd_history_sync,
        description=(
            "Download the filings that are new, newest first, then write the cards and\n"
            "reports. The first sync of a fund fetches [history].months and can take a while;\n"
            "an interrupted one resumes where it stopped."
        ),
    )
    history_sync.add_argument(
        "--max-downloads",
        type=int,
        metavar="N",
        help="download at most N filings this time; the rest wait for the next sync",
    )
    _add_command(
        history_sub,
        common,
        "report",
        handler=cmd_history_report,
        description="Rewrite the files under _reports/ from what is stored. Uses no network.",
    )
    _add_command(
        history_sub,
        common,
        "status",
        handler=cmd_history_status,
        description="What is stored, waiting and retired, per fund and filing type.",
    )

    add_command(
        "audit",
        handler=cmd_audit,
        description=(
            "Look through the source's whole listing for documents of a registered fund that\n"
            "were not captured. It only reports; it never downloads. `run` already does this,\n"
            "at the pace of [audit].frequency."
        ),
    )
    add_command(
        "reconcile",
        handler=cmd_reconcile,
        description="Repair what an interrupted run left. `run` already does this when it starts.",
    )
    add_command(
        "purge",
        handler=cmd_purge,
        description=(
            "Delete the date directories older than [retention].days. `run` already does\n"
            "this; use it to apply a shorter window without a sweep."
        ),
    )
    return parser


def _bootstrap(args: argparse.Namespace) -> Config:
    # These may be absent rather than None: the shared flags use SUPPRESS so the
    # subparser cannot overwrite a value given before the subcommand.
    config = load(getattr(args, "config", None))
    if getattr(args, "verbose", False):
        config = _with_debug(config)
    configure(config.logging)

    # Announced only now, once logging exists. A defaults-only load is a warning
    # rather than a note: the built-in roots are `./var/...`, so someone with a
    # config file elsewhere would otherwise be writing to a different archive
    # than they think.
    if config.source_path is None:
        log.warning(
            "no config file found; using built-in defaults",
            extra={
                "searched": ", ".join(str(p) for p in CONFIG_SEARCH_PATH),
                "data_root": str(config.paths.data_root),
                "documents_root": str(config.paths.documents_root),
            },
        )
    else:
        log.debug("configuration loaded", extra={"config_file": str(config.source_path)})
    return config


def _with_debug(config: Config) -> Config:
    from dataclasses import replace

    return replace(config, logging=replace(config.logging, level="DEBUG"))


# ---------------------------------------------------------------------- helpers


@contextlib.contextmanager
def _manifest(config: Config, *, exclusive: bool = False) -> Iterator[ManifestRepo]:
    """The manifest, open for the length of a `with` block.

    `exclusive` also holds the run lock, for a command that changes the manifest
    or the archive. Without it such a change races a run in progress: a document
    being downloaded looks exactly like one a crash left behind, and a held lock
    is the only thing that tells them apart. A busy lock surfaces as exit 3.
    """
    with contextlib.ExitStack() as stack:
        if exclusive:
            stack.enter_context(ProcessLock(config.paths.lock_file))
        connection = connect(config.paths.manifest_file)
        stack.callback(connection.close)
        yield ManifestRepo(connection)


@contextlib.contextmanager
def _history(config: Config) -> Iterator[HistoryRepo]:
    """The structured-filing history, open for reading."""
    from .history import store

    connection = store.connect(config.paths.history_file)
    try:
        yield store.HistoryRepo(connection)
    finally:
        connection.close()


def _registered(config: Config) -> tuple[FundsFile, list[Scope]]:
    """The watch list, saying so when it is empty; the caller then has nothing to do."""
    funds_file = FundsFile.load(config.paths.funds_file)
    scopes = funds_file.scopes()
    if not scopes:
        print("No funds registered. Add one with `fii-docs-watcher add`.")
    return funds_file, scopes


class _Cancelled(Exception):
    """The person was asked and declined. Nothing was changed and nothing failed."""


class _Refused(Exception):
    """The arguments do not settle what to do. Carries the lines that help fix them."""

    def __init__(self, message: str, lines: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.lines = tuple(lines)


def _has_a_human() -> bool:
    """Whether somebody can both read a question and answer it.

    A scheduled invocation must never wait on input that cannot come, and with
    stdout redirected the question itself would go unseen.
    """
    return sys.stdin.isatty() and sys.stdout.isatty()


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        print()
        raise _Cancelled from None


def _confirm(question: str) -> None:
    if _ask(f"{question} [y/N] ").lower() not in {"y", "yes"}:
        raise _Cancelled


def _pick(heading: str, lines: Sequence[str]) -> int:
    """The index of the line a person chooses. Only call it when there is one."""
    print(f"{heading}\n")
    for position, line in enumerate(lines, start=1):
        print(f"  {position:2}. {line}")
    print()
    while True:
        answer = _ask(f"Choose 1-{len(lines)}, or Enter to cancel: ")
        if not answer:
            raise _Cancelled
        if answer.isdecimal() and 1 <= int(answer) <= len(lines):
            return int(answer) - 1
        print(f"  {answer!r} is not one of the choices")


# --------------------------------------------------------------------- commands


def cmd_run(config: Config, args: argparse.Namespace) -> int:
    report = execute(config, monitor=args.monitor, dry_run=args.dry_run)
    _print_summary(report)
    code = report.exit_code

    # Pipeline B rides the sweep: one schedule for both, native or container.
    # It runs after A has released its lock, so a long backfill never holds the
    # archive's, and A's outcome is already settled before B can fail.
    if _sweep_runs_history(config, args) and not report.interrupted:
        code = max(code, _run_history(config))
    return code


def _sweep_runs_history(config: Config, args: argparse.Namespace) -> bool:
    """Only the sweep, and never a dry run: the monitor's firings are too
    frequent for B's months-long revalidation scan, and the daily sweep
    refreshes the structured filings overnight anyway."""
    return config.history.enabled and not args.monitor and not args.dry_run


def _run_history(config: Config) -> int:
    """Pipeline B after a sweep, isolated: whatever happens here never changes
    what A did, only the exit code."""
    from .history import job

    try:
        history = job.execute_sync(config)
    except LockHeldError:
        # Someone is already syncing -- a manual `history sync`, typically.
        # That one covers this sweep, so this is not a failure.
        log.warning("history sync skipped: another one holds the history lock")
        return ExitCode.OK
    except WatcherError as exc:
        log.log(getattr(exc, "severity", logging.ERROR), "history sync failed: %s", exc)
        return ExitCode.PARTIAL
    except Exception:
        log.exception("history sync failed; the documents run is unaffected")
        return ExitCode.PARTIAL
    _print_history_summary(history)
    return history.exit_code


def cmd_add(config: Config, args: argparse.Namespace) -> int:
    by_cnpj, term = _add_query(args)
    # Checked before the registry loads: a typo should not wait on a download.
    cnpj = _typed_cnpj(term) if by_cnpj else None

    funds_file = FundsFile.load(config.paths.funds_file)

    # `add` writes the watch list and stops there; it never queries Fundos.NET.
    # Turning a CNPJ into Fundos.NET ids costs one query per class against a
    # source whose successful responses take a minute as often as not, so
    # registering a fund used to mean waiting on what is really the next run's
    # work -- and the next run resolves every unresolved scope anyway. The CVM
    # registry is still read, because it is a local file once cached: it names
    # back what was just registered.
    snapshot = RegistryCache(config.cvm, config.paths.cvm_cache).load(config.source.user_agent)
    if cnpj is None:
        cnpj = _choose_by_name(snapshot, term)

    ticker = (args.ticker or "").strip() or None
    registered = next((s for s in funds_file.scopes() if s.normalized_cnpj == cnpj), None)
    if registered is not None:
        return _update_registered(config, funds_file, registered, ticker, args.this_entity_only)

    # Having just picked a fund by name, being asked for its ticker is the
    # natural next question.
    if not by_cnpj and ticker is None and _has_a_human():
        ticker = _ask("Ticker (optional, Enter to skip): ") or None

    scope = Scope(
        # As typed, unless a leading zero was lost on the way here.
        cnpj=term.strip() if by_cnpj and typed_digits(term) == cnpj else cnpj,
        mode=ScopeMode.THIS_ENTITY_ONLY if args.this_entity_only else ScopeMode.FUND_AND_CLASSES,
        ticker=ticker,
    )
    funds_file.add_scope(scope)
    pending = _describe_from_registry(scope, snapshot) if snapshot is not None else []
    funds_file.update_scope(scope)
    funds_file.save(backup=config.paths.funds_backup)

    print(f"Registered {_describe_scope(scope)}")
    if scope.cvm_status:
        print(f"  CVM {scope.cvm_code}, {scope.cvm_status}")
    # A monoclass fund is its own only entity, so listing it would just repeat
    # the line above. Several classes are worth spelling out: one CNPJ was
    # typed and more than one thing is now being watched because of it.
    if len(pending) > 1:
        print(f"  {len(pending)} entities to monitor:")
        for entity in pending:
            print(f"    {format_masked(entity.cnpj)}  {entity.kind:<5}  {entity.legal_name[:60]}")
    print("  Fundos.NET ids are resolved by the next run; `run --dry-run` does only that.")
    return ExitCode.OK


def _add_query(args: argparse.Namespace) -> tuple[bool, str]:
    """What `add` was given, and whether to read it as a CNPJ rather than a name.

    The bare query is a CNPJ when it is only digits and CNPJ punctuation; a flag
    forces the reading.
    """
    given = [value for value in (args.query, args.cnpj, args.name) if value is not None]
    if len(given) > 1:
        raise _Refused("name the fund once: QUERY, --cnpj or --name")
    if not given or not given[0].strip():
        raise _Refused('name the fund: add 08.431.747/0001-06, or add "kinea renda"')
    if args.query is None:
        return args.cnpj is not None, given[0]
    return typed_digits(args.query) is not None, args.query


def _typed_cnpj(text: str) -> str:
    try:
        return parse_typed(text)
    except ValueError as exc:
        raise _Refused(f"{exc}. To search for it in names, use --name") from None


def _update_registered(
    config: Config,
    funds_file: FundsFile,
    scope: Scope,
    ticker: str | None,
    this_entity_only: bool,
) -> int:
    """Apply to a registered fund the options that were given, and only those.

    An option left out says nothing: reading its absence as "clear this" is how
    repeating `add` used to erase a ticker.
    """
    changes = []
    if ticker is not None and ticker != scope.ticker:
        changes.append(f"ticker {scope.ticker or '(none)'} -> {ticker}")
        scope.ticker = ticker
    if this_entity_only and scope.mode is not ScopeMode.THIS_ENTITY_ONLY:
        changes.append(f"scope {scope.mode.value} -> {ScopeMode.THIS_ENTITY_ONLY.value}")
        scope.mode = ScopeMode.THIS_ENTITY_ONLY
    if not changes:
        print(f"Already registered: {_describe_scope(scope)}")
        return ExitCode.OK
    funds_file.update_user_fields(scope)
    funds_file.save(backup=config.paths.funds_backup)
    print(f"Updated {_describe_scope(scope)}")
    for change in changes:
        print(f"  {change}")
    return ExitCode.OK


def _describe_from_registry(scope: Scope, snapshot: RegistrySnapshot) -> list[RegistryEntity]:
    """Name a freshly registered scope from the local CVM registry.

    Returns the entities the scope will be resolved into, so the user can see
    what registering one CNPJ actually put on the watch list. Nothing here
    reaches the network, which is the point: the confirmation is worth having
    and it is free once the registry archive is cached.

    A CNPJ the registry has never heard of is a warning rather than a refusal.
    The snapshot is a daily file, so a fund registered the day it opens is
    legitimately absent from it, and the user may know better than a
    yesterday-old copy of the registry.
    """
    cnpj = scope.normalized_cnpj or ""
    anchor, entities = snapshot.expand(cnpj)
    if anchor is None:
        print(
            f"warning: the CVM registry holds no fund or class this robot can monitor under "
            f"{format_masked(cnpj) or scope.cnpj}. It was registered anyway; check the number "
            "if the next run cannot resolve it.",
            file=sys.stderr,
        )
        return []

    scope.legal_name = anchor.legal_name
    scope.cvm_code = anchor.cvm_code
    scope.cvm_status = anchor.situation
    if scope.mode is ScopeMode.THIS_ENTITY_ONLY:
        return [snapshot.lookup(cnpj) or anchor]
    return entities


# How many matches of a name are worth reading; past it the name is too vague.
_MAX_CHOICES = 25

_TICKER_SHAPE = re.compile(r"[A-Za-z]{4}\d{2}")


def _choose_by_name(snapshot: RegistrySnapshot | None, term: str) -> str:
    """Interactive disambiguation, against the CVM registry rather than Fundos.NET.

    A scope is registered by CNPJ, and Fundos.NET never returns one -- so
    searching it by name could only ever show the user a list they then had to
    resolve to a CNPJ themselves. The registry has both fields, and searching it
    is local: instant, instead of waiting on a source that stalls for a minute
    at a time.
    """
    if snapshot is None:
        raise _Refused(
            "the CVM registry is unavailable, so names cannot be searched; "
            "use the CNPJ: add 08.431.747/0001-06"
        )
    matches = snapshot.search_by_name(term, limit=None)
    if not matches:
        if _TICKER_SHAPE.fullmatch(term.strip()):
            raise _Refused(
                f"no fund is named {term!r}, and the CVM registry has no tickers; use the CNPJ "
                f'or part of the name: add "part of the name" --ticker {term.strip().upper()}'
            )
        raise _Refused(f"no FII or FIAGRO matches {term!r} in the CVM registry")

    shown = matches[:_MAX_CHOICES]
    lines = [
        f"{format_masked(entity.cnpj)}  {entity.kind:<5} {entity.legal_name[:66]}"
        + ("" if entity.active else f"  [{entity.situation}]")
        for entity in shown
    ]
    found = f"{term!r} matches {len(matches)} fund(s) or class(es)"
    if len(matches) > len(shown):
        found += f"; showing {len(shown)}, use more of the name to see the rest"
    if not _has_a_human():
        raise _Refused(
            f"{found}. Without a terminal, use the CNPJ: add {format_masked(shown[0].cnpj)}", lines
        )
    if len(matches) == 1:
        return matches[0].cnpj
    return shown[_pick(f"{found}:", lines)].cnpj


@dataclass(frozen=True)
class _Column:
    """One column of the `list` table.

    `caption` marks a column that describes a fund rather than identifying it:
    when every listed row agrees on its value, it is printed once above the
    table under that caption instead of repeated on every line. The caption has
    room for words the column header cannot fit.
    """

    key: str
    title: str
    caption: str = ""
    align_right: bool = False
    elastic: bool = False

    @property
    def hoistable(self) -> bool:
        return bool(self.caption)


_LIST_COLUMNS = (
    _Column("ticker", "TICKER"),
    _Column("state", "ST", caption="state"),
    _Column("cnpj", "CNPJ"),
    _Column("confirmed", "CONFIRMED", caption="cnpj confirmed by a download"),
    _Column("fnet_id", "FNET ID", align_right=True),
    _Column("fnet_type", "TYPE", caption="fnet fund type", align_right=True),
    _Column("cvm", "CVM", align_right=True),
    _Column("cvm_status", "CVM STATUS", caption="cvm status"),
    _Column("mode", "MODE", caption="mode"),
    _Column("expansion", "EXPANSION", caption="expansion"),
    _Column("name", "NAME", elastic=True),
)

# Below this a name column stops being worth reading, so a narrow terminal gets
# a line that overflows rather than a column of ellipses.
_MIN_ELASTIC_WIDTH = 24


def _terminal_width() -> int:
    """Usable width, with a sane answer when the output is a pipe or a file."""
    return max(60, shutil.get_terminal_size(fallback=(100, 24)).columns)


def _shorten(value: str, width: int) -> str:
    return value if len(value) <= width else value[: max(1, width - 1)] + "\u2026"


def _display_order(scopes: list[Scope]) -> list[Scope]:
    """Sort funds the way the reader scans them: alphabetically by ticker.

    The ticker is the handle a person holds a fund by, so an unordered listing
    is a linear search even when it fits on one screen. A fund with no ticker
    has no handle to scan for and goes last, in name order; the CNPJ breaks any
    remaining tie so the same watch list always prints in the same order.
    """
    return sorted(
        scopes,
        key=lambda scope: (
            not scope.ticker,
            (scope.ticker or "").upper(),
            fold_name(scope.legal_name or ""),
            scope.normalized_cnpj or "",
        ),
    )


def _list_rows(scopes: list[Scope]) -> list[dict[str, str]]:
    """One row per entity, with the fund's own cells blank after the first.

    A multiclass scope is still one fund to the reader, so repeating its name,
    mode and CVM registration on every class row would bury the ids and CNPJs
    that are the only things differing between them. An unresolved scope has no
    entity yet and contributes a single row.
    """
    rows: list[dict[str, str]] = []
    for scope in scopes:
        fund = {
            "ticker": scope.ticker or "-",
            "state": "ok" if scope.resolved else "UNRESOLVED",
            # Blank, not a dash: an unknown cell says nothing, and `_hoist_common`
            # reads it as "no opinion" rather than as a value the rows disagree on.
            "cvm": scope.cvm_code or "",
            "cvm_status": scope.cvm_status or "",
            "mode": scope.mode.value,
            "expansion": scope.expansion.value,
            "name": scope.legal_name or "",
        }
        if not scope.entities:
            rows.append({**fund, "cnpj": format_masked(scope.cnpj) or scope.cnpj})
            continue
        for position, entity in enumerate(scope.entities):
            entity_cells = {
                "cnpj": format_masked(entity.cnpj) or entity.cnpj,
                # Whether a downloaded file has proved this entity's CNPJ, not
                # how the fund was registered -- see `fetch._validate_and_confirm_cnpj`.
                "confirmed": "yes" if entity.cnpj_confirmed else "not yet",
                "fnet_id": str(entity.fundosnet_id),
                "fnet_type": str(entity.fnet_fund_type),
            }
            if position == 0:
                name = fund["name"] or entity.fnet_fund_description
                rows.append({**fund, **entity_cells, "name": name})
            else:
                rows.append({**entity_cells, "name": entity.fnet_fund_description})
    return rows


def _hoist_common(
    rows: list[dict[str, str]], columns: tuple[_Column, ...]
) -> tuple[dict[str, str], list[_Column]]:
    """Split the columns into what every row agrees on and what still varies.

    Blank cells are continuation rows of a fund already described above, not
    disagreement, so they are ignored; a column nobody filled in at all is
    dropped entirely rather than hoisted as an empty fact.
    """
    common: dict[str, str] = {}
    kept: list[_Column] = []
    for column in columns:
        values = {row.get(column.key, "") for row in rows}
        values.discard("")
        if not values:
            continue
        if column.hoistable and len(values) == 1:
            common[column.caption] = values.pop()
        else:
            kept.append(column)
    return common, kept


def _render_table(rows: list[dict[str, str]], columns: list[_Column], width: int) -> list[str]:
    widths = {
        column.key: max(len(column.title), *(len(row.get(column.key, "")) for row in rows))
        for column in columns
    }
    elastic = [column for column in columns if column.elastic]
    if elastic:
        gutters = 2 * (len(columns) - 1)
        fixed = sum(w for key, w in widths.items() if key not in {c.key for c in elastic})
        share = (width - fixed - gutters) // len(elastic)
        for column in elastic:
            widths[column.key] = max(_MIN_ELASTIC_WIDTH, min(widths[column.key], share))

    def line(cells: dict[str, str]) -> str:
        parts = []
        for column in columns:
            text = _shorten(cells.get(column.key, ""), widths[column.key])
            size = widths[column.key]
            parts.append(text.rjust(size) if column.align_right else text.ljust(size))
        return "  ".join(parts).rstrip()

    rule = "  ".join("-" * widths[column.key] for column in columns)
    return [line({column.key: column.title for column in columns}), rule, *(line(r) for r in rows)]


def cmd_list(config: Config, args: argparse.Namespace) -> int:
    _, all_scopes = _registered(config)
    if not all_scopes:
        return ExitCode.OK

    query = getattr(args, "query", None) or ""
    scopes, _ = _find(all_scopes, query)
    if query and not scopes:
        print(f"No registered fund matches {query!r}. {len(all_scopes)} registered in total.")
        return ExitCode.OK

    rows = _list_rows(_display_order(scopes))
    common, columns = _hoist_common(rows, _LIST_COLUMNS)
    entities = sum(len(scope.entities) for scope in scopes)
    print(f"\n{len(scopes)} fund(s), {entities} entity(ies)")

    if common:
        caption_width = max(len(caption) for caption in common)
        print("\ncommon to all")
        for caption, value in common.items():
            print(f"  {caption.ljust(caption_width)}  {value}")

    print()
    for text in _render_table(rows, columns, _terminal_width()):
        print(text)
    print()
    if query:
        print(f"showing {len(scopes)} of {len(all_scopes)} registered fund(s)\n")
    return ExitCode.OK


def _find(scopes: list[Scope], query: str) -> tuple[list[Scope], bool]:
    """The registered funds a query names, and whether it names them exactly.

    An exact ticker or CNPJ outranks everything else: part of a name is looked
    for only when no fund is identified outright.
    """
    exact = [scope for scope in scopes if scope.identified_by(query)]
    if exact:
        return exact, True
    return [scope for scope in scopes if scope.matches(query)], False


def _describe_scope(scope: Scope) -> str:
    parts = (scope.ticker, format_masked(scope.cnpj), scope.legal_name or "(name not known yet)")
    return "  ".join(part for part in parts if part)


def _select_scope(scopes: list[Scope], query: str, usage: str) -> tuple[Scope, bool]:
    """The one fund a query names, and whether that is settled.

    Settled means an exact identifier, or a person who chose from the list. A
    single match by part of a name is not: the fund that was meant may be gone
    from the list, leaving another one that happens to share the word. The
    caller has to confirm it, and without a terminal it is refused here, with
    `usage` -- the command, `{}` standing for the fund -- filled in.
    """
    if not query.strip():
        raise _Refused(f"name the fund: {usage.format('TICKER')}")
    matches, exact = _find(scopes, query)
    if not matches:
        raise _Refused(
            f"no registered fund matches {query!r}; `fii-docs-watcher list` shows them all"
        )
    if len(matches) == 1 and (exact or _has_a_human()):
        return matches[0], exact

    lines = [_describe_scope(scope) for scope in matches]
    if _has_a_human():
        return matches[_pick(f"{query!r} matches {len(matches)} registered funds:", lines)], True
    if len(matches) == 1:
        raise _Refused(
            f"{query!r} is not an exact ticker or CNPJ, so its match needs confirming on a "
            f"terminal; without one, use: {usage.format(_identifier(matches[0], scopes))}",
            lines,
        )
    raise _Refused(f"{query!r} matches {len(matches)} registered funds; use the CNPJ", lines)


def _identifier(scope: Scope, scopes: list[Scope]) -> str:
    """What to type to name this fund and no other: its ticker, or else its CNPJ."""
    if scope.ticker and len(_find(scopes, scope.ticker)[0]) == 1:
        return scope.ticker
    return format_masked(scope.cnpj) or scope.cnpj


def cmd_ticker(config: Config, args: argparse.Namespace) -> int:
    """Set or clear the ticker on an already-registered fund."""
    funds_file, scopes = _registered(config)
    if not scopes:
        return ExitCode.OK

    scope, settled = _select_scope(scopes, args.query, "ticker {}")
    given = args.clear or args.set is not None
    if not given and not _has_a_human():
        raise _Refused("without a terminal, give --set TICKER or --clear")

    print(_describe_scope(scope))
    if given:
        if not settled:
            _confirm("Change the ticker of this fund?")
        new_ticker = "" if args.clear else args.set.strip()
    else:
        new_ticker = _ask("New ticker (blank clears, Ctrl-D cancels): ")

    if (scope.ticker or "") == new_ticker:
        print("  ticker unchanged")
        return ExitCode.OK

    previous = scope.ticker
    scope.ticker = new_ticker or None
    funds_file.update_user_fields(scope)
    funds_file.save(backup=config.paths.funds_backup)

    print(f"  ticker {previous or '(none)'} -> {scope.ticker or '(none)'}")
    # Worth saying plainly: the prefix in a filename is a snapshot taken when the
    # document was downloaded, and old files are never renamed (spec 5.4).
    print("  Existing files keep their names; only future downloads use the new prefix.")
    return ExitCode.OK


def cmd_rm(config: Config, args: argparse.Namespace) -> int:
    """Stop following a fund: remove it from the watch list."""
    funds_file, scopes = _registered(config)
    if not scopes:
        return ExitCode.OK

    scope, settled = _select_scope(scopes, args.query, "rm {} --yes")

    entity_ids = [entity.fundosnet_id for entity in scope.entities]
    print(_describe_scope(scope))
    print(f"  {len(entity_ids)} monitored entity(ies)")

    # Say what will happen to the documents before asking, because "remove the
    # fund" and "delete its files" are different things and only one of them is
    # reversible.
    with _manifest(config) as repo:
        on_disk = len(repo.available_for_entities(entity_ids))
    print(f"  {on_disk} document(s) currently in the archive")
    if args.delete_documents:
        print("  those files WILL BE DELETED (--delete-documents)")
    else:
        print(f"  those files stay and age out normally within {config.retention.days} day(s)")

    # `--yes` answers for an exact identifier, never for part of a name.
    if not (args.yes and settled):
        if not _has_a_human():
            raise _Refused("without a terminal to confirm on, pass --yes")
        _confirm("\nStop following this fund?")

    # Exclusive only from here: holding the lock through the question above
    # would make a scheduled run fail for as long as a person takes to answer.
    with _manifest(config, exclusive=True) as repo:
        if not funds_file.remove_scope(scope):
            print("error: the entry disappeared before it could be removed", file=sys.stderr)
            return ExitCode.PARTIAL
        funds_file.save(backup=config.paths.funds_backup)

        # Discovery stops asking about this fund, but the download queue is
        # built from the manifest, so its backlog has to be stood down too.
        abandoned = repo.abandon_pending(entity_ids)
        # The watermark and last error describe monitoring that is over. The
        # document rows stay: those record what the source actually published.
        repo.forget_entities(entity_ids)

        removed_files = 0
        if args.delete_documents:
            # Read again under the lock: a run may have landed more since the count.
            documents = repo.available_for_entities(entity_ids)
            if documents:
                removed_files = _delete_documents(config, repo, documents)

    print(f"\nRemoved {format_masked(scope.cnpj)} from the watch list.")
    if abandoned:
        print(f"  {abandoned} queued document(s) will no longer be downloaded")
    if args.delete_documents:
        print(f"  {removed_files} archived file(s) deleted")
    elif on_disk:
        print(f"  {on_disk} archived file(s) left in place; they age out with retention")
    print(f"  a copy of the previous list is in {config.paths.funds_backup}")
    return ExitCode.OK


def _delete_documents(config: Config, repo: ManifestRepo, documents: list) -> int:
    """Delete archived files for a removed fund, then mark their rows purged."""
    from .pipeline import purge

    removed = purge.remove_files(config, documents)
    repo.mark_documents_purged(removed)
    return len(removed)


def cmd_reconcile(config: Config, _args: argparse.Namespace) -> int:
    from .pipeline import reconcile

    with _manifest(config, exclusive=True) as repo:
        report = reconcile.run(repo, config)
    print(
        f"promoted={report.promoted} requeued={report.requeued} "
        f"staging_files_removed={report.parts_removed}"
    )
    for mismatch in report.hash_mismatches:
        print(f"  hash mismatch: {mismatch}", file=sys.stderr)
    return ExitCode.PARTIAL if report.hash_mismatches else ExitCode.OK


def cmd_purge(config: Config, _args: argparse.Namespace) -> int:
    from .pipeline import purge

    window = retention_window(config.retention.days)
    with _manifest(config, exclusive=True) as repo:
        report = purge.run(repo, config, window)
    print(
        f"frontier={to_dir_name(window.first)} directories_removed={report.directories_removed} "
        f"files_removed={report.files_removed} rows_marked={report.rows_marked}"
    )
    return ExitCode.PARTIAL if report.errors else ExitCode.OK


def cmd_audit(config: Config, _args: argparse.Namespace) -> int:
    from .pipeline import audit

    scopes = FundsFile.load(config.paths.funds_file).scopes()
    with _manifest(config) as repo, FnetClient(config.source) as client:
        report = audit.run(client, repo, scopes, config.audit, force=True)

    print(f"examined={report.documents_examined} unmatched={len(report.unmatched)}")
    for message in report.unmatched:
        print(f"  {message}", file=sys.stderr)
    return ExitCode.OK


def cmd_status(config: Config, _args: argparse.Namespace) -> int:
    window = retention_window(config.retention.days)
    monitored_ids = {
        entity.fundosnet_id
        for scope in FundsFile.load(config.paths.funds_file).scopes()
        for entity in scope.entities
    }
    with _manifest(config) as repo:
        counts = repo.counts_by_state()
        available = repo.available_in_window(window.first, window.last)
        # Only funds still on the watch list: a gap for a fund you removed on
        # purpose is not a loss to report.
        stale = repo.stale_watermarks(window.first, monitored_ids)
        cursors = repo.all_listing_cursors()

    print(f"retention window: {window}  ({window.days} dates, including today)")
    for line in _window_lines(config):
        print(f"                  {line}")
    print(f"manifest:         {config.paths.manifest_file}")
    print("\ndocuments by state:")
    for state, count in sorted(counts.items()):
        print(f"  {state:<12} {count}")
    if not counts:
        print("  (empty)")
    print(f"\navailable inside the window: {len(available)}")

    if cursors:
        print("\nmonitor listing cursors:")
        for row in cursors:
            print(f"  tipoFundo={row['fund_type']}: through {row['last_delivery_at']}")

    if stale:
        print("\nwatermark gaps beyond the retention window:", file=sys.stderr)
        for row in stale:
            print(
                f"  entity {row['fundosnet_id']}: last complete scan through "
                f"{row['last_window_end']}",
                file=sys.stderr,
            )

    _print_history_overview(config)
    return ExitCode.OK


def _print_history_overview(config: Config) -> None:
    """The structured-filing history in a few lines: per filing type, all funds."""
    from .history import kinds

    path = config.paths.history_file
    print(f"\nstructured filings: {path}")
    print(f"  {_history_schedule(config)}")
    if not path.exists():
        print("  (nothing stored yet)")
        return

    with _history(config) as repo:
        rows = repo.counts()
        last_synced = repo.last_synced_at()

    by_kind: dict[str, list] = {}
    for row in rows:
        by_kind.setdefault(row["kind"], []).append(row)
    if last_synced:
        print(f"  last synced {last_synced}")
    if not by_kind:
        print("  (nothing stored yet)")
        return

    pending = 0
    for kind in kinds.FilingKind:
        kind_rows = by_kind.get(kind.value, [])
        if not kind_rows:
            continue
        live = sum(row["live"] or 0 for row in kind_rows)
        funds = sum(1 for row in kind_rows if row["live"])
        pending += sum(row["pending"] or 0 for row in kind_rows)
        firsts = [row["first_reference"] for row in kind_rows if row["first_reference"]]
        lasts = [row["last_reference"] for row in kind_rows if row["last_reference"]]
        span = f"{min(firsts)} .. {max(lasts)}" if firsts and lasts else ""
        print(f"  {kinds.LABELS[kind]:<28} {live:>5} in {funds:>3} fund(s)  {span}".rstrip())
    if pending:
        print(f"  {pending} filing(s) waiting to download")
    print("  per fund: `fii-docs-watcher history status`")


def cmd_doctor(config: Config, _args: argparse.Namespace) -> int:
    """Check everything a first run depends on, before it matters."""
    from .clock import DEFAULT_TIMEZONE, now, source_tz

    problems: list[str] = []
    print(f"fii-docs-watcher {__version__}")
    print(f"config:          {describe_source(config)}")
    origin = "default" if config.source.timezone == DEFAULT_TIMEZONE else "configured"
    print(f"timezone:        {source_tz()} ({origin}; independent of the host)")
    print(f"local now:       {now().isoformat(timespec='seconds')}")
    print(f"today:           {to_dir_name(today())}")
    print(f"data root:       {config.paths.data_root}")
    print(f"documents root:  {config.paths.documents_root}")
    print(f"retention:       {config.retention.days} dates")
    for line in _window_lines(config):
        print(f"                 {line}")
    formats = ", ".join(config.download.formats)
    suffix = "" if config.download.all_formats else "  (other formats are not downloaded)"
    print(f"formats:         {formats}{suffix}")
    print(f"page length:     {config.source.page_length}")
    print(f"read timeout:    {config.source.read_timeout_seconds}s")

    try:
        prepare_roots(config)
        print("roots:           ok (staging is on the same filesystem as the archive)")
    except (OSError, WatcherError) as exc:
        problems.append(str(exc))
        print(f"roots:           FAILED - {exc}", file=sys.stderr)

    try:
        with _manifest(config):
            pass
        print("manifest:        ok")
    except Exception as exc:
        problems.append(f"manifest: {exc}")
        print(f"manifest:        FAILED - {exc}", file=sys.stderr)

    try:
        with _history(config) as repo:
            stored = sum(row["live"] or 0 for row in repo.counts())
        print(f"history:         ok ({stored} live filing(s), {config.history.months} months deep)")
        print(f"                 {_history_schedule(config)}")
    except Exception as exc:
        problems.append(f"history: {exc}")
        print(f"history:         FAILED - {exc}", file=sys.stderr)

    try:
        counts = []
        with FnetClient(config.source) as client:
            for fund_type in servable_fund_types():
                payload = client.get(
                    "listarTodasCategoriaPorTipoFundo", {"idTipoFundo": fund_type}
                ).json()
                counts.append(f"type {fund_type}: {len(payload)}")
        print(f"fundos.net:      ok (document categories -- {', '.join(counts)})")
    except Exception as exc:
        problems.append(f"fundos.net: {exc}")
        print(f"fundos.net:      FAILED - {exc}", file=sys.stderr)

    try:
        registry = RegistryCache(config.cvm, config.paths.cvm_cache)
        snapshot = registry.load(config.source.user_agent)
        if snapshot is None:
            problems.append("cvm registry: unavailable")
            print("cvm registry:    FAILED - unavailable", file=sys.stderr)
        else:
            print(
                f"cvm registry:    ok ({snapshot.fund_count} funds, "
                f"{snapshot.class_count} classes)"
            )
    except Exception as exc:
        problems.append(f"cvm registry: {exc}")
        print(f"cvm registry:    FAILED - {exc}", file=sys.stderr)

    print()
    if problems:
        print(f"{len(problems)} problem(s) found.", file=sys.stderr)
        return ExitCode.PARTIAL
    print("All checks passed.")
    return ExitCode.OK


def cmd_history_sync(config: Config, args: argparse.Namespace) -> int:
    from .history import job

    if args.max_downloads is not None and args.max_downloads < 1:
        print("error: --max-downloads must be at least 1", file=sys.stderr)
        return ExitCode.CONFIG
    report = job.execute_sync(config, max_downloads=args.max_downloads)
    _print_history_summary(report)
    return report.exit_code


def cmd_history_report(config: Config, _args: argparse.Namespace) -> int:
    from .history import job

    report = job.execute_report(config)
    _print_history_summary(report)
    return report.exit_code


def cmd_history_status(config: Config, _args: argparse.Namespace) -> int:
    from .history import kinds

    path = config.paths.history_file
    print(f"history:  {path}")
    print(
        f"depth:    {config.history.months} months by default; "
        f"re-filings rechecked over {config.history.revalidate_months}"
    )
    if not path.exists():
        print("\n(empty -- run `fii-docs-watcher history sync`)")
        return ExitCode.OK

    scopes = FundsFile.load(config.paths.funds_file).scopes()
    with _history(config) as repo:
        counts: dict[int, list] = {}
        for row in repo.counts():
            counts.setdefault(row["fundosnet_id"], []).append(row)
        for scope in _display_order(scopes):
            depth = scope.history_months or config.history.months
            for entity in scope.entities:
                state = repo.sync_state(entity.fundosnet_id)
                print(f"\n{scope.label}  (fundosnet_id {entity.fundosnet_id}, {depth} months)")
                if state:
                    print(
                        f"  covered from {state['oldest_date']}, "
                        f"last synced {state['last_synced_at']}"
                    )
                rows = counts.get(entity.fundosnet_id, [])
                if not rows:
                    print("  (nothing stored yet)")
                for row in rows:
                    label = kinds.LABELS.get(kinds.FilingKind(row["kind"]), row["kind"])
                    span = f"{row['first_reference'] or '?'} .. {row['last_reference'] or '?'}"
                    extras = ""
                    if row["pending"]:
                        extras += f"  pending={row['pending']}"
                    if row["retired"]:
                        extras += f"  retired={row['retired']}"
                    print(f"  {label:<36} {row['live']:>4}  {span}{extras}")
    return ExitCode.OK


# ---------------------------------------------------------------------- output


def _section(title: str) -> None:
    print(f"\n{title}")


def _row(label: str, text: str) -> None:
    print(f"  {label:<14}{text}")


def _span(window: RetentionWindow) -> str:
    return f"{window.first} .. {window.last} ({window.days} dates)"


def _print_history_summary(report: HistoryReport) -> None:
    _section("Structured filings")
    s = report.sync
    if s:
        unresolved = (
            f"; {len(s.unresolved_scopes)} fund(s) not resolved yet" if s.unresolved_scopes else ""
        )
        _row("funds", f"{s.entities} listed, {s.entities_failed} failed{unresolved}")
        _row("filings", f"{s.listed} seen, {s.new} new, {s.retired} retired")
        capped = " (capped by --max-downloads)" if s.capped else ""
        _row(
            "downloads",
            f"{s.downloaded} ok, {s.download_failed} failed, {s.pending} still pending{capped}",
        )
        if s.reparsed:
            _row("reparsed", str(s.reparsed))
        _row("cards", f"{report.cards_written} written, {report.cards_removed} removed")
    if report.tickers:
        for line in report.tickers.filled:
            _row("ticker learned", line)
    if report.reports:
        skipped = (
            f"; {len(report.reports.skipped)} fund(s) without history"
            if report.reports.skipped
            else ""
        )
        _row("reports", f"{len(report.reports.written)} file(s){skipped}")
    if s and s.interrupted:
        print("\n  interrupted by a shutdown signal; the next sync resumes where this one stopped")
    _print_problems(
        (s.warnings if s else []) + (report.tickers.conflicts if report.tickers else []),
        (s.errors if s else []) + report.errors,
    )


def _print_problems(warnings: list[str], errors: list[str]) -> None:
    """The tail both run summaries share: what needs a look, on stderr."""
    # stdout is block-buffered when piped (cron, a log file, `2>&1 | less`);
    # without this the problems land above the section they belong to.
    sys.stdout.flush()
    for title, items in (("Warnings", warnings), ("Errors", errors)):
        if items:
            print(f"\n{title}", file=sys.stderr)
            for item in items:
                print(f"  {item}", file=sys.stderr)
    print()


def _window_lines(config: Config) -> list[str]:
    """Both discovery windows resolved against today, each named after its profile.

    Printed by `doctor` and `status` so that which dates each profile asks
    about is verifiable without spending a sweep to find out.
    """
    lines = []
    for command, monitor in (("run", False), ("run --monitor", True)):
        window = retention_window(config.sweep_days(monitor=monitor))
        lines.append(f"{window} ({window.days} dates), swept by `{command}`")
    return lines


def _history_schedule(config: Config) -> str:
    """Which command keeps the structured filings current, for `doctor` and `status`."""
    if config.history.enabled:
        return "synced after each `run` (never `run --monitor`)"
    return "not synced by `run` ([history].enabled = false); `history sync` only"


def _print_summary(report: RunReport) -> None:
    _section(f"Documents ({'monitor' if report.monitor else 'sweep'})")
    if report.window is not None:
        _row("retention", _span(report.window))
    # Only when it differs: a run that asked about two days must not read like
    # one that asked about seven, and repeating an identical window would just
    # be noise on the profile that has only ever had the one.
    if report.discovery_window is not None and report.discovery_window != report.window:
        _row("discovery", _span(report.discovery_window))
    if report.reconcile and (
        report.reconcile.promoted or report.reconcile.requeued or report.reconcile.parts_removed
    ):
        r = report.reconcile
        _row(
            "reconciled",
            f"{r.promoted} adopted, {r.requeued} requeued, "
            f"{r.parts_removed} staging file(s) removed",
        )
    _row(
        "funds",
        f"{report.scopes_resolved} resolved, {report.scopes_failed} failed, "
        f"{report.scopes_total} total",
    )
    if report.abandoned:
        _row("stood down", f"{report.abandoned} queued document(s) whose fund left the watch list")
    if report.discovery:
        d = report.discovery
        _row(
            "scanned",
            f"{d.entities_scanned} entities, {d.entities_failed} failed; "
            f"{d.documents_seen} documents seen, {d.documents_new} new",
        )
    if report.supersede and (
        report.supersede.detected or report.supersede.files_removed or report.supersede.deferred
    ):
        sp = report.supersede
        deferred = f", {sp.deferred} deferred" if sp.deferred else ""
        _row(
            "superseded",
            f"{sp.detected} detected, {sp.files_removed} file(s) removed, "
            f"{sp.pending_cancelled} cancelled{deferred}",
        )
    if report.downloads:
        f = report.downloads
        extras = ""
        if f.skipped:
            extras += f"; {f.skipped} not in a configured format"
        if f.deferred:
            extras += f"; {f.deferred} deferred"
        _row(
            "downloads",
            f"{f.downloaded} ok, {f.failed} failed, {f.bytes_written:,} bytes{extras}",
        )
    if report.inbox:
        i = report.inbox
        superseded = f", {i.superseded} superseded" if i.superseded else ""
        _row("inbox", f"{i.path} ({i.documents} document(s){superseded})")
    if report.purge:
        p = report.purge
        _row(
            "purge",
            f"{p.directories_removed} directories, {p.files_removed} files removed",
        )
    if report.audit and report.audit.ran:
        _row(
            "audit",
            f"{report.audit.documents_examined} examined, "
            f"{len(report.audit.unmatched)} unmatched",
        )
    if report.interrupted:
        print("\n  interrupted by a shutdown signal; the next run resumes from the manifest")
    _print_problems(report.warnings, report.errors)


def _unexpected_arguments(args: argparse.Namespace, extra: Sequence[str]) -> str | None:
    """What to do about leftover words, which are nearly always an unquoted name."""
    typed = [getattr(args, "name", None), getattr(args, "query", None)]
    words = [word for word in typed if word is not None]
    # `add --name kinea renda` parses: the second word lands in QUERY.
    if not extra and len(words) < 2:
        return None
    if not words or any(len(word) > 1 and word.startswith("-") for word in extra):
        return f"unrecognized arguments: {' '.join(extra)}"
    flag = "--name " if typed[0] is not None else ""
    name = " ".join([*words, *extra])
    return f'one fund at a time; quote a name with spaces: {args.command} {flag}"{name}"'


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args, extra = parser.parse_known_args(argv)
    problem = _unexpected_arguments(args, extra)
    if problem:
        parser.error(problem)
    if not hasattr(args, "handler"):
        getattr(args, "help_parser", parser).print_help(sys.stderr)
        return ExitCode.CONFIG
    try:
        config = _bootstrap(args)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return ExitCode.CONFIG

    try:
        return args.handler(config, args)
    except _Refused as exc:
        print(f"error: {exc}", file=sys.stderr)
        for line in exc.lines:
            print(f"  {line}", file=sys.stderr)
        return ExitCode.CONFIG
    except _Cancelled:
        print("Cancelled; nothing was changed.")
        return ExitCode.OK
    except LockHeldError as exc:
        log.error("another instance is already running", extra={"error": str(exc)})
        return ExitCode.LOCKED
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return ExitCode.PARTIAL
    except WatcherError as exc:
        log.log(getattr(exc, "severity", logging.ERROR), str(exc))
        return ExitCode.PARTIAL


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
