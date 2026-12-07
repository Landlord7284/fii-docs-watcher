"""One run, start to finish.

The canonical mode of operation is one-shot: do the work, exit with a meaningful
code. Anything periodic -- cron, a timer, a scheduler -- is packaging built on
top of this, never the other way round. Nothing here assumes a working
directory, a container, an orchestrator or a credential.

Order matters:

    reconcile  first, so an interrupted run is healed before anything new starts
    registry   once per run, as a snapshot rather than a per-scope lookup
    resolve    scopes that need it; the sweep also picks up a resolved fund's
               classes that the registry lists and the scope does not monitor
    discover   the whole discovery window, per entity
    supersede  detect, before fetching: never download what a re-filing replaced
    fetch      whatever is pending, including retries from earlier runs
    supersede  sweep, after fetching: delete a replaced file once its winner landed
    inbox      after fetching, so it reflects what actually landed
    purge      last, so nothing is deleted before it has been indexed
    audit      last of all, and never able to fail the job
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from .clock import RetentionWindow, retention_window
from .config import Config
from .cvm.registry import RegistryCache, RegistrySnapshot
from .errors import ScopeResolutionError, WatcherError, YamlConflictError
from .fnet.client import FnetClient
from .lock import ProcessLock, ShutdownSignal
from .manifest.db import connect
from .manifest.repo import ManifestRepo
from .pipeline import audit, discover, fetch, inbox, purge, reconcile, supersede
from .scope.models import ExpansionState, Scope
from .scope.resolver import extend_scope, resolve_scope
from .scope.yaml_store import FundsFile

log = logging.getLogger(__name__)


class ExitCode:
    OK = 0
    PARTIAL = 1  # Ran, but something was skipped or failed in isolation.
    CONFIG = 2
    LOCKED = 3


@dataclass
class RunReport:
    """What one run did. Rendered by the CLI and used to choose the exit code.

    Both windows are recorded because the two profiles differ in exactly one of
    them: `window` is what the archive holds and what purge, the inbox and the
    watermark check are measured against, and `discovery_window` is what this
    particular run asked the source about. A run that swept two days must not
    read like a run that swept seven.
    """

    window: RetentionWindow | None = None
    discovery_window: RetentionWindow | None = None
    monitor: bool = False
    reconcile: reconcile.ReconcileReport | None = None
    discovery: discover.DiscoveryReport | None = None
    downloads: fetch.FetchReport | None = None
    supersede: supersede.SupersedeReport | None = None
    inbox: inbox.InboxReport | None = None
    purge: purge.PurgeReport | None = None
    audit: audit.AuditReport | None = None
    scopes_total: int = 0
    scopes_resolved: int = 0
    scopes_failed: int = 0
    # Queued documents stood down because their fund left the watch list.
    abandoned: int = 0
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    interrupted: bool = False

    @property
    def exit_code(self) -> int:
        if self.errors or self.scopes_failed or self.interrupted:
            return ExitCode.PARTIAL
        if self.discovery and (
            self.discovery.entities_failed
            or self.discovery.incomplete_scans
            or self.discovery.invalid_rows
            or self.discovery.listing_read_failures
        ):
            return ExitCode.PARTIAL
        if self.downloads and self.downloads.failed:
            return ExitCode.PARTIAL
        if self.supersede and self.supersede.errors:
            return ExitCode.PARTIAL
        if self.purge and self.purge.errors:
            return ExitCode.PARTIAL
        return ExitCode.OK


def prepare_roots(config: Config) -> None:
    """Create both roots and verify the one assumption that would silently break atomicity.

    The staging directory has to sit on the same filesystem as the date
    directories, because `rename` is only atomic within one filesystem. If it
    ever were not, a crash could leave a half-copied file where a complete one
    is expected -- so this is checked rather than assumed.
    """
    config.paths.data_root.mkdir(parents=True, exist_ok=True)
    config.paths.documents_root.mkdir(parents=True, exist_ok=True)
    config.paths.tmp_dir.mkdir(parents=True, exist_ok=True)
    config.paths.inbox_dir.mkdir(parents=True, exist_ok=True)

    for directory in (config.paths.documents_root, config.paths.tmp_dir, config.paths.inbox_dir):
        try:
            directory.chmod(config.files.directory_mode)
        except OSError:  # pragma: no cover - the share may forbid chmod
            log.debug("could not set directory mode", extra={"dir": str(directory)})

    documents_device = config.paths.documents_root.stat().st_dev
    tmp_device = config.paths.tmp_dir.stat().st_dev
    if documents_device != tmp_device:
        raise WatcherError(
            f"{config.paths.tmp_dir} is on a different filesystem from "
            f"{config.paths.documents_root}; rename would not be atomic and a crash could "
            "leave a partial file in the archive"
        )


def sync_scopes(
    client: FnetClient,
    funds_file: FundsFile,
    snapshot: RegistrySnapshot | None,
    config: Config,
    report: RunReport,
    *,
    extend: bool = False,
) -> list[Scope]:
    """Resolve any scope that needs it and write the results back to the YAML.

    A scope that cannot be resolved is reported and skipped; the others carry on.
    An already-resolved scope survives a CVM outage untouched, which is the whole
    point of separating the registry refresh from monitoring.

    With `extend`, a resolved scope is also compared with the registry, and any
    entity the registry lists for it but it does not monitor is resolved and
    added -- a class created after registration, one whose earlier resolution
    failed, or one a person deleted from funds.yaml to have its id re-resolved.
    The comparison is local; only a missing entity costs requests. A failure
    there never takes the scope out of the run: it keeps what it had.
    """
    scopes = funds_file.scopes()
    report.scopes_total = len(scopes)

    needs_resolution = [scope for scope in scopes if not scope.resolved]
    if needs_resolution and snapshot is None:
        message = (
            f"{len(needs_resolution)} scope(s) need resolving but no CVM registry snapshot is "
            "available; they are skipped this run and already-resolved scopes continue"
        )
        report.warnings.append(message)
        log.error(
            "cannot resolve new scopes without a CVM snapshot",
            extra={"pending": len(needs_resolution)},
        )

    usable: list[Scope] = []
    changed = False

    for scope in scopes:
        if scope.resolved:
            if extend and snapshot is not None:
                changed |= _extend(client, snapshot, scope, funds_file, report)
            usable.append(scope)
            report.scopes_resolved += 1
            continue
        if snapshot is None:
            report.scopes_failed += 1
            continue
        try:
            resolve_scope(client, snapshot, scope)
            funds_file.update_scope(scope)
            changed = True
            usable.append(scope)
            report.scopes_resolved += 1
        except (ScopeResolutionError, WatcherError) as exc:
            report.scopes_failed += 1
            report.errors.append(f"{scope.label}: {exc}")
            scope.expansion = ExpansionState.PARTIAL
            log.error(
                "scope could not be resolved and is skipped this run",
                extra={"scope": scope.label, "error": str(exc)},
            )

    if changed:
        _save(funds_file, config, report)
    return usable


def _extend(
    client: FnetClient,
    snapshot: RegistrySnapshot,
    scope: Scope,
    funds_file: FundsFile,
    report: RunReport,
) -> bool:
    try:
        added = extend_scope(client, snapshot, scope)
    except WatcherError as exc:
        report.warnings.append(f"{scope.label}: could not resolve its new entities: {exc}")
        log.warning(
            "could not resolve a scope's new entities; it keeps the ones it has",
            extra={"scope": scope.label, "error": str(exc)},
        )
        return False
    if added:
        funds_file.update_scope(scope)
    return bool(added)


def _save(funds_file: FundsFile, config: Config, report: RunReport) -> None:
    """Persist the funds file, treating a concurrent human edit as recoverable."""
    try:
        funds_file.save(backup=config.paths.funds_backup)
    except YamlConflictError as exc:
        report.errors.append(str(exc))
        log.error(
            "funds file was edited while the robot was running; the robot's update was "
            "discarded and will be reapplied next run",
            extra={"path": str(funds_file.path)},
        )


def execute(
    config: Config,
    *,
    monitor: bool = False,
    dry_run: bool = False,
) -> RunReport:
    """Run the pipeline once. Assumes logging is already configured.

    `monitor` selects the frequent profile. It changes which configured integer
    becomes the discovery window, and -- because the global audit is a scan of
    the entire day's listing and the most expensive request a run makes -- it
    declines the audit, which the daily sweep is there to run, and leaves
    resolved funds' new classes to the sweep as well. Everything else
    is identical between the profiles: supersede, the inbox, purge and the
    watermark check stay measured against the retention window, and both
    windows end on the same `today`, read once.
    """
    report = RunReport(monitor=monitor)
    window = retention_window(config.retention.days)
    discovery_window = retention_window(config.sweep_days(monitor=monitor))
    report.window = window
    report.discovery_window = discovery_window
    # What this run asks about, once: the per-entity lines that follow leave
    # the window out rather than repeat it on every one of them.
    context: dict[str, object] = {"profile": "monitor" if monitor else "sweep"}
    if discovery_window != window:
        context["discovery"] = discovery_window
    context["retention"] = window
    if discovery_window.first > window.first:
        # Said once here instead of `watermark_advanced=no` on every entity.
        context["watermark"] = "held (discovery does not reach the retention frontier)"
    context["formats"] = config.download.formats
    if dry_run:
        context["dry_run"] = True
    context["config"] = config.source_path or "built-in defaults"
    log.info("run starting", extra=context)

    prepare_roots(config)

    with ProcessLock(config.paths.lock_file), ShutdownSignal() as shutdown:
        connection = connect(config.paths.manifest_file)
        try:
            repo = ManifestRepo(connection)

            report.reconcile = reconcile.run(repo, config)

            funds_file = FundsFile.load(config.paths.funds_file)
            registry = RegistryCache(config.cvm, config.paths.cvm_cache)
            snapshot = registry.load(config.source.user_agent)

            with FnetClient(config.source) as client:
                # Comparing every resolved fund with the registry is local, but a
                # hit costs a name search per missing entity, and a class that
                # never resolves would cost one on every firing. The sweep is
                # the profile that pays for that; the monitor keeps what it has.
                scopes = sync_scopes(
                    client, funds_file, snapshot, config, report, extend=not monitor
                )

                # A fund can leave the watch list by being edited out of
                # funds.yaml rather than through `rm`, and its backlog would
                # otherwise keep downloading. This uses *every* configured
                # scope, resolved or not: an entity that merely failed to
                # resolve this run is still configured and keeps its queue,
                # while one that belongs to no scope at all has really gone.
                configured_ids = {
                    entity.fundosnet_id
                    for scope in funds_file.scopes()
                    for entity in scope.entities
                }
                report.abandoned = repo.abandon_pending_outside(configured_ids)
                if report.abandoned:
                    log.warning(
                        "stood down queued documents whose fund is no longer configured",
                        extra={"documents": report.abandoned},
                    )

                if not scopes:
                    log.warning(
                        "no usable scopes; add one with `fii-docs-watcher add --cnpj ...`",
                        extra={"funds_file": str(config.paths.funds_file)},
                    )
                    return report

                if dry_run:
                    log.info(
                        "dry run: stopping before discovery",
                        extra={
                            "scopes": len(scopes),
                            "entities": sum(len(s.entities) for s in scopes),
                        },
                    )
                    return report

                # The composition root's one profile decision below this line.
                # The monitor discovers through the listing gate: the listing
                # gates which per-entity queries the firing spends; it never
                # routes a document. The sweep queries every entity, always,
                # and remains the completeness guarantee.
                discover_profile = discover.run_monitor if monitor else discover.run
                report.discovery = discover_profile(
                    client,
                    repo,
                    scopes,
                    discovery_window,
                    page_length=config.source.page_length,
                    should_stop=lambda: shutdown.requested,
                    # Passed so the watermark rule is derived from the two
                    # windows rather than from the profile: a sweep narrower
                    # than retention must not claim to have observed the days
                    # it never asked about.
                    retention=window,
                )
                # Scoped to entities somebody still monitors: a gap only means
                # documents were lost if anyone was following the fund.
                monitored_ids = {e.fundosnet_id for s in scopes for e in s.entities}
                report.warnings.extend(
                    discover.check_watermarks(repo, window, monitored_ids)
                )

                # Before fetching: a document already replaced by a re-filing is
                # dropped from the queue rather than downloaded and then deleted.
                detected = supersede.detect(repo, window)

                report.downloads = fetch.run(
                    client, repo, config, scopes, should_stop=lambda: shutdown.requested
                )

                # After fetching: the replacement is on disk now, if it was ever
                # going to be, which is the condition for deleting what it replaced.
                swept = supersede.sweep(repo, config, window)
                report.supersede = supersede.SupersedeReport(
                    detected=detected.detected,
                    pending_cancelled=detected.pending_cancelled,
                    files_removed=swept.files_removed,
                    deferred=swept.deferred,
                    errors=detected.errors + swept.errors,
                )

                # Confirmations earned during fetching belong in the YAML, so a
                # CNPJ already validated is not revalidated on every future run.
                refreshed = bool(report.discovery and report.discovery.descriptions_refreshed)
                if refreshed or any(e.cnpj_confirmed for s in scopes for e in s.entities):
                    for scope in scopes:
                        funds_file.update_scope(scope)
                    _save(funds_file, config, report)

                report.inbox = inbox.run(repo, config, window)
                report.purge = purge.run(repo, config, window)

                # The monitor never audits. The audit is a global-listing scan
                # of the whole day, per fund type -- the costliest request in a
                # run, and detective-only. Paying it on every firing of the
                # frequent profile would spend the request budget on a check
                # the daily sweep is there to make.
                if not monitor and not shutdown.requested:
                    report.audit = audit.run(client, repo, scopes, config.audit)
                    report.warnings.extend((report.audit or audit.AuditReport()).unmatched)

            report.interrupted = shutdown.requested
        finally:
            connection.close()

    if report.reconcile:
        report.warnings.extend(report.reconcile.hash_mismatches)
    if report.downloads:
        report.warnings.extend(report.downloads.cnpj_divergences)

    log.info("run finished", extra={"exit_code": report.exit_code})
    return report


def load_and_execute(config_path: Path | str | None, **kwargs: object) -> RunReport:
    """Convenience wrapper used by tests and by the scheduler-free entry point."""
    from .config import load
    from .logging_setup import configure

    config = load(config_path)
    configure(config.logging)
    return execute(config, **kwargs)  # type: ignore[arg-type]
