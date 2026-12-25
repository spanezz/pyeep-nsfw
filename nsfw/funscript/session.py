import logging
import json
import datetime as dt
from pathlib import Path
from collections.abc import Sequence, Generator
from typing import NamedTuple, Self

from .base import FunscriptError
from .axis import Axis, AxisIter

log = logging.getLogger("restim.funscript")


class Action(NamedTuple):
    """The state of all axes at an instant."""

    time_ms: int
    axes: dict[str, int | None]


class Session:
    "Aggregated data from multiple funscript axes." ""

    def __init__(self, name: str, axes: Sequence[Axis] = ()) -> None:
        #: File name
        self.name = name
        #: Axes that make up the session
        self.axes: dict[str, Axis] = {a.name: a for a in axes}

    def actions(self) -> Generator[Action]:
        """Iterate the axes' positions at all known instants."""
        iters: list[AxisIter] = [AxisIter(a) for a in self.axes.values()]

        last_actions: dict[str, int | None] = {
            a.name: None for a in self.axes.values()
        }
        while iters:
            time_ms: int | None = None
            actions: dict[str, int]
            drop: list[AxisIter] = []

            # Collect data with the earliest timestamp from all axes
            for ci in iters:
                if (action := ci.peek()) is None:
                    drop.append(ci)
                    continue
                if time_ms is None or action.at < time_ms:
                    time_ms = action.at
                    actions = {ci.name: action.pos}
                elif action.at == time_ms:
                    actions[ci.name] = action.pos

            # Create the aggregated position dict for this instant
            last_actions.update(actions)
            if time_ms is not None:
                for ci in iters:
                    ci.pop_time_ms(time_ms)
                yield Action(time_ms, last_actions)

            # Remove exausted axes
            for ci in drop:
                iters.remove(ci)

    def plot(self) -> None:
        import matplotlib.pyplot as plt
        import matplotlib.dates as mdates
        import numpy as np

        # Arbitrary epoch, as plotting dates needs datetime instances
        start = dt.datetime(1970, 1, 1)
        fix, ax = plt.subplots(nrows=len(self.axes), sharex=True)
        # TODO: plot r and phi for alpha and beta
        for idx, axis in enumerate(self.axes.values()):
            x = np.array(
                [start + dt.timedelta(milliseconds=a.at) for a in axis.actions]
            )
            y = np.array([a.pos for a in axis.actions])
            ax[idx].set_title(axis.name)
            ax[idx].plot(x, y)
        ax[0].xaxis.set_major_formatter(mdates.DateFormatter("%H:%M:%S"))
        plt.show()

    def extract(
        self, since: dt.timedelta | None, until: dt.timedelta | None
    ) -> Self:
        res = self.__class__(self.name)
        for axis in self.axes.values():
            res.axes[axis.name] = axis.extract(since, until)
        return res

    def save(self, path: Path) -> None:
        """Save to funscripts in the given directory."""
        for axis in self.axes.values():
            if axis.name:
                fname = f"{self.name}.{axis.name}.funscript"
            else:
                fname = f"{self.name}.funscript"
            axis.save(path / fname)

    @classmethod
    def load(cls, path: Path, name: str | None) -> Self:
        """
        Load a session from a directory and an optional session name.

        :param path: path where the funscripts are found
        :param name: common file name (without extensions) of the funscripts to
          load

        If name is not provided, it is assumed (and enforced) that all
        funscripts found in path share the same name.
        """
        session_name: str | None = None
        axes: list[Axis] = []
        for f in path.iterdir():
            if not f.suffix == ".funscript":
                log.debug("%s: not a funscript file", f)
                continue
            if len(f.suffixes) < 2:
                axis_name = ""
            else:
                axis_name = f.suffixes[-2][1:]
            f_name = f.name.split(".", 1)[0]
            if name is not None and f_name != name:
                continue
            if session_name is None:
                session_name = f_name
            elif session_name != f_name:
                raise FunscriptError(
                    path,
                    "session name was not given"
                    " and the path contains multiple sessions",
                )
            log.debug("%s: valid file found", f)
            axes.append(Axis.load(f, axis_name))

        if session_name is None:
            raise FunscriptError(path, f"no axes found {name=}")

        return cls(session_name, axes)
