import csv
import os
import re
import datetime as dt
import time as tm
from functools import cached_property
from collections.abc import Generator
from pathlib import Path
from typing import NamedTuple

import xdg


class Filter(NamedTuple):
    """Filtering options for session files."""

    name_regex: re.Pattern[str] | None = None
    since: dt.datetime | None = None
    until: dt.datetime | None = None
    min_duration: dt.timedelta | None = None
    max_duration: dt.timedelta | None = None


class Session:
    def __init__(self, sessions: "Sessions", path: Path) -> None:
        self.session = sessions
        self.path = path

    @cached_property
    def start_time(self) -> dt.datetime:
        parsed = dt.datetime.strptime(
            self.path.name, "%Y%m%d-%H%M%S-session.csv"
        )
        return parsed.replace(tzinfo=dt.UTC)

    @cached_property
    def duration(self) -> dt.timedelta:
        with self.path.open("rb") as fd:
            endpos = fd.seek(0, os.SEEK_END)
            if endpos == 0:
                # File is empty, no need to read it
                return dt.timedelta(0)

            # Read the last line of the file
            start_from = max(0, endpos - 500)
            fd.seek(start_from, os.SEEK_SET)
            last_line: bytes | None = None
            for line in fd:
                last_line = line
            if last_line is None:
                return dt.timedelta(0)
            # Nanoseconds from session start
            ns_delta = int(last_line.split(b",")[0])
            return dt.timedelta(seconds=ns_delta / 1_000_000_000)

    def matches(self, session_filter: Filter) -> bool:
        if (
            session_filter.name_regex is not None
            and not session_filter.name_regex.fullmatch(self.path.name)
        ):
            return False
        if (
            session_filter.since is not None
            and self.start_time < session_filter.since
        ):
            return False
        if (
            session_filter.until is not None
            and self.start_time > session_filter.until
        ):
            return False
        if (
            session_filter.min_duration is not None
            and self.duration < session_filter.min_duration
        ):
            return False
        if (
            session_filter.max_duration is not None
            and self.duration > session_filter.max_duration
        ):
            return False

        return True


class SessionWriter:
    def __init__(self, data_dir: Path) -> None:
        self.session_start = tm.time_ns()
        now = dt.datetime.fromtimestamp(self.session_start / 1_000_000_000)
        self.path = data_dir / f"{now:%Y%m%d-%H%M%S}-session.csv"
        self.fd = self.path.open("wt")
        self.csvout = csv.writer(self.fd)

    def append(self, **channels: float) -> None:
        """Append data for one or more named channels."""
        ts = tm.time_ns() - self.session_start
        for name, value in channels.items():
            self.csvout.writerow((ts, name, value))

    def close(self) -> None:
        self.fd.close()


class Sessions:
    def __init__(self) -> None:
        self.resource = "restimdj"
        self.data_dir = Path(xdg.BaseDirectory.save_data_path(self.resource))

    def list(self, session_filter: Filter | None = None) -> Generator[Session]:
        for path in self.data_dir.iterdir():
            if path.suffix != ".csv":
                continue

            session = Session(self, path)

            if session_filter is not None and not session.matches(
                session_filter
            ):
                continue

            yield session

    def create(self) -> SessionWriter:
        return SessionWriter(self.data_dir)
