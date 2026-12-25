import abc
import argparse
from pathlib import Path
from typing import override

import numpy as np

from rich.console import Console
from rich.table import Table

from pyeep.utils.cmdline import Command
from pyeep.utils.systemd_time import parse_timespan
from .funscript import Session

console = Console()


def format_duration(time_ms: int) -> str:
    # Convert to seconds, ignore milliseconds
    time_ms //= 1000
    res: list[str] = []
    if time_ms > 3600:
        res.append(f"{time_ms // 3600}h")
    time_ms %= 3600
    if time_ms > 60:
        res.append(f"{time_ms // 60}m")
    time_ms %= 60
    if time_ms > 0:
        res.append(f"{time_ms}s")
    return " ".join(res)


class FunscriptCommand(Command, abc.ABC):
    """Base for commands that process a single funscript session."""

    @override
    @classmethod
    def add_args(cls, parser: argparse.ArgumentParser) -> None:
        super().add_args(parser)
        parser.add_argument(
            "--name",
            "-n",
            type=str,
            help="session name, in case the directory"
            " contains multiple sessions",
        )
        parser.add_argument(
            "path", type=Path, help="directory where funscripts are stored"
        )

    @override
    def run(self) -> None:
        super().run()
        self.session = Session.load(self.args.path, self.args.name)


class Info(FunscriptCommand):
    """Show information about a funscript session."""

    @override
    def run(self) -> None:
        super().run()
        actions = list(self.session.actions())

        table = Table(title=f"{self.session.name} stats")
        table.add_column("Name")
        table.add_column("Value")
        table.add_row("Name", self.session.name)
        table.add_row(
            "Duration",
            format_duration(actions[-1].time_ms - actions[0].time_ms),
        )
        table.add_row("Axes", str(len(self.session.axes)))
        console.print(table)

        table = Table(title="Stats by channel")
        table.add_column("Name")
        table.add_column("Samples")
        table.add_column("Min")
        table.add_column("Max")
        table.add_column("Avg")
        for axis in sorted(self.session.axes.values(), key=lambda a: a.name):
            values = np.array([a.pos for a in axis.actions])
            table.add_row(
                axis.name,
                str(len(axis.actions)),
                str(values.min()),
                str(values.max()),
                f"{values.mean():.2f}",
            )
        console.print(table)


class Plot(FunscriptCommand):
    """Plot a funscript session."""

    @override
    def run(self) -> None:
        super().run()
        self.session.plot()


class Extract(FunscriptCommand):
    """Extract an interval from a funscript session."""

    @override
    @classmethod
    def add_args(cls, parser: argparse.ArgumentParser) -> None:
        super().add_args(parser)
        parser.add_argument(
            "--since", "-S", type=parse_timespan, help="start timespan"
        )
        parser.add_argument(
            "--until", "-U", type=parse_timespan, help="end timespan"
        )
        parser.add_argument("dest", type=Path, help="destination directory")

    @override
    def run(self) -> None:
        super().run()
        extract = self.session.extract(
            since=self.args.since, until=self.args.until
        )
        self.args.dest.mkdir(exist_ok=True)
        extract.save(self.args.dest)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Manage Restim funscript sessions"
    )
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
