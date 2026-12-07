"""Log formatting -- specifically, which clock the timestamps come from."""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime

import pytest

from fii_docs_watcher.clock import DEFAULT_TIMEZONE, set_timezone, source_tz
from fii_docs_watcher.logging_setup import _JsonFormatter, _TextFormatter


def _record() -> logging.LogRecord:
    return logging.LogRecord(
        name="fii_docs_watcher.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="something happened",
        args=None,
        exc_info=None,
    )


def _offset_for(record: logging.LogRecord) -> str:
    return datetime.fromtimestamp(record.created, tz=source_tz()).strftime("%z")


class TestTimestampsFollowTheSource:
    """The host timezone must not reach the logs.

    A container left in UTC would otherwise stamp an event at one date while
    filing the document under another, for the very same event.
    """

    @pytest.fixture(autouse=True)
    def restore_default(self):
        # Process-wide state; leaving it changed re-dates every later test.
        yield
        set_timezone(DEFAULT_TIMEZONE)

    def test_text_timestamps_carry_the_source_offset(self) -> None:
        record = _record()
        rendered = _TextFormatter().format(record)
        assert _offset_for(record) in rendered

    def test_json_timestamps_carry_the_source_offset(self) -> None:
        record = _record()
        payload = json.loads(_JsonFormatter().format(record))
        assert payload["ts"].endswith(_offset_for(record))

    def test_changing_the_zone_changes_the_stamp(self) -> None:
        record = _record()

        set_timezone("UTC")
        in_utc = _TextFormatter().format(record)
        set_timezone("Asia/Tokyo")
        in_tokyo = _TextFormatter().format(record)

        assert "+0000" in in_utc
        assert "+0900" in in_tokyo
        assert in_utc != in_tokyo

    def test_the_zone_is_read_per_call_not_bound_at_import(self) -> None:
        # A formatter built before the configuration is loaded still has to
        # honour the zone installed afterwards -- `config.load()` calls
        # `set_timezone()` after this module has long been imported.
        formatter = _TextFormatter()
        set_timezone("UTC")
        assert "+0000" in formatter.format(_record())

    def test_a_hostile_host_zone_does_not_reach_the_stamp(
        self, hostile_host_timezone: str
    ) -> None:
        # The tests above never set `TZ`, so they would pass even if
        # `formatTime` fell back to libc `localtime`. This one arms that trap:
        # the host says +0900 while the source says -0300, and a leak shows up
        # as the wrong offset on every line.
        set_timezone("America/Sao_Paulo")
        record = _record()

        assert "-0300" in _TextFormatter().format(record)
        assert json.loads(_JsonFormatter().format(record))["ts"].endswith("-0300")
        # Vacuity guard: without this the host may simply have been -0300 too.
        assert time.localtime().tm_gmtoff == 9 * 3600

    def test_a_hostile_host_zone_does_not_shift_the_date(
        self, hostile_host_timezone: str
    ) -> None:
        # The failure this whole arrangement exists to prevent: an event logged
        # under one date while the document it describes is filed under another.
        set_timezone("America/Sao_Paulo")
        record = _record()
        record.created = datetime(
            2026, 8, 15, 1, 30, tzinfo=UTC
        ).timestamp()

        stamp = _TextFormatter().format(record)
        assert "2026-08-14" in stamp  # 22:30 in Sao Paulo
        assert "2026-08-15" not in stamp  # 10:30 in Tokyo, the wrong day


class TestTheTextLineReadsCleanly:
    """A person reads these: the subject first, no repr quotes, no package path."""

    def _line(self, name: str = "fii_docs_watcher.pipeline.discover", **extra) -> str:
        record = _record()
        record.name = name
        record.__dict__.update(extra)
        return _TextFormatter().format(record)

    def test_context_keeps_the_order_the_call_site_gave(self) -> None:
        line = self._line(scope="KNRI11", fundosnet_id=21189, found=8, new=0)
        assert line.endswith("something happened  scope=KNRI11 fundosnet_id=21189 found=8 new=0")

    def test_the_package_path_is_dropped_from_the_logger(self) -> None:
        assert " discover " in self._line()
        assert " history.sync " in self._line("fii_docs_watcher.history.sync")
        assert "fii_docs_watcher" not in self._line()

    def test_values_are_quoted_only_when_they_have_spaces(self) -> None:
        from datetime import date

        from fii_docs_watcher.clock import RetentionWindow

        window = RetentionWindow(date(2026, 10, 9), date(2026, 12, 7), 60)
        line = self._line(
            retention=window, formats=["pdf", "xml"], config="/a b/c.toml", dry_run=True
        )
        assert 'retention=2026-10-09..2026-12-07 formats=pdf,xml config="/a b/c.toml"' in line
        assert "dry_run=yes" in line

    def test_no_colour_unless_asked(self) -> None:
        assert "\033[" not in self._line()
        assert "\033[" in _TextFormatter(colour=True).format(_record())

    def test_no_color_is_honoured(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from fii_docs_watcher.logging_setup import _wants_colour

        class Tty:
            def isatty(self) -> bool:
                return True

        assert _wants_colour(Tty())  # type: ignore[arg-type]
        monkeypatch.setenv("NO_COLOR", "1")
        assert not _wants_colour(Tty())  # type: ignore[arg-type]
