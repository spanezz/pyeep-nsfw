import abc
import argparse
import datetime as dt
import fnmatch
import logging
import re
from collections.abc import Generator
from pathlib import Path
from typing import override, Any

from rich.console import Console
from rich.table import Table

from pyeep.utils.cmdline import Command
from pyeep.utils.systemd_time import parse_timespan, parse_timestamp
from .sessions import Sessions, Session, Filter

console = Console()


def format_tdelta_short(td: dt.timedelta) -> str:
    has_days: bool = False
    has_hours: bool = False
    res: list[str] = []
    if td.days > 0:
        res.append(f"{td.days}d")
        has_days = True
    if td.seconds > 3600:
        res.append(f"{td.seconds // 3600}h")
        has_hours = True
    if not has_days and td.seconds > 60:
        res.append(f"{(td.seconds // 60) % 60}m")
    if not has_hours:
        res.append(f"{td.seconds % 60}s")
    return " ".join(res)


def format_tdelta(td: dt.timedelta) -> str:
    hours: int = 0
    if td.days > 0:
        hours = td.days * 24
    hours += td.seconds // 3600
    minutes = (td.seconds // 60) % 60
    seconds = td.seconds % 60
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


class SessionCommand(Command, abc.ABC):
    def __init__(self, args: argparse.Namespace) -> None:
        super().__init__(args)
        self.sessions_store = Sessions()


class SessionsCommand(SessionCommand):
    @override
    @classmethod
    def add_args(cls, parser: argparse.ArgumentParser) -> None:
        super().add_args(parser)
        parser.add_argument(
            "--name",
            "-n",
            type=str,
            help="glob match the session filename",
        )
        parser.add_argument(
            "--since",
            "-S",
            type=parse_timestamp,
            help="ignore sesions started before this date",
        )
        parser.add_argument(
            "--until",
            "-U",
            type=parse_timestamp,
            help="ignore sesions started after this date",
        )
        parser.add_argument(
            "--lt",
            type=parse_timespan,
            help="ignore sesions shorter than this time",
        )
        parser.add_argument(
            "--gt",
            type=parse_timespan,
            help="ignore sesions longer than this time",
        )

    def __init__(self, args: argparse.Namespace) -> None:
        super().__init__(args)
        self.filter: Filter = Filter(
            name_regex=(
                re.compile(fnmatch.translate(self.args.name))
                if self.args.name
                else None
            ),
            since=self.args.since,
            until=self.args.until,
            min_duration=self.args.gt,
            max_duration=self.args.lt,
        )

    def sessions(self) -> Generator[Session]:
        yield from self.sessions_store.list(session_filter=self.filter)


class List(SessionsCommand, name="ls"):
    """List saved sessions."""

    @override
    def run(self) -> None:
        super().run()
        table = Table(title="Sessions")
        table.add_column("Name")
        table.add_column("Started")
        table.add_column("Duration")
        # table.add_column("Description", overflow="fold")
        # table.add_column("Proj")
        # table.add_column("W", justify="right")
        # table.add_column("H", justify="right")
        # table.add_column("Lat")
        # table.add_column("Lon")
        # table.add_column("Source")
        for session in self.sessions():
            table.add_row(
                session.path.name,
                session.start_time.astimezone().strftime("%Y-%m-%d %H:%M:%S"),
                format_tdelta(session.duration),
                # area.description,
                # area.projection,
                # str(area.width),
                # str(area.height),
                # area.lat_range,
                # area.lon_range,
                # "system" if not area.local else "local",
            )
        console.print(table)


class Remove(SessionsCommand, name="rm"):
    """Remove matching sessions."""

    @override
    def run(self) -> None:
        super().run()
        for session in self.sessions():
            session.path.unlink()
            print(f"{session.path}: deleted")


def main() -> None:
    parser = argparse.ArgumentParser(description="Manage RestimDJ sessions")
    subparsers = parser.add_subparsers(help="sub-commands", dest="command")
    Command.add_subparsers(subparsers)
    args = parser.parse_args()
    if args.command is None:
        parser.print_help()
        raise SystemExit(1)

    command_cls = Command.commands[args.command]
    command = command_cls(args)
    command.run()


if __name__ == "__main__":
    main()
