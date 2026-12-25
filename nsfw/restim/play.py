import logging
import argparse
import asyncio
import time as tm
from pathlib import Path
from typing import override, Unpack

from pyeep.app.asynccmd import ApplicationAsyncCmdClientApp
from pyeep.app.base import AppEvent, BaseAppArgs

from nsfw.funscript.session import Session

from .restim import Restim


class NondriftingWait:
    def __init__(self) -> None:
        self.initial_ns: int = tm.monotonic_ns()

    async def sleep_until(self, next_time_ns: int) -> None:
        next_ns = self.initial_ns + next_time_ns
        now_ns = tm.monotonic_ns()
        await asyncio.sleep((next_ns - now_ns) / 1_000_000_000)


class Play(ApplicationAsyncCmdClientApp):
    """DJ Jog console input."""

    def __init__(self, **kwargs: Unpack[BaseAppArgs]) -> None:
        super().__init__(**kwargs)
        self.interface.term.merge_window_size = 3
        self.restim = Restim(name="restim", addr=self.args.ws, hub=self)
        self.session = Session.load(self.args.path, self.args.session)

    @override
    @classmethod
    def argparser(
        cls, description: str | None = None
    ) -> argparse.ArgumentParser:
        parser = super().argparser(description)
        parser.add_argument(
            "--ws",
            type=str,
            default="ws://localhost:12346/tcode",
            help="Restim t-code websocket URL to connect to",
        )
        parser.add_argument("path", type=Path, help="Funscript path")
        parser.add_argument(
            "--session", "-s", type=str, help="Session name in funscript path"
        )
        return parser

    @override
    async def init(self) -> None:
        await super().init()
        await self.add_component(self.restim)
        await self.restim.wait_connected()
        await self.start_task(self.play_thread())

    @override
    async def main_welcome_user(self) -> None:
        await super().main_welcome_user()

    async def play_thread(self) -> None:
        waiter = NondriftingWait()
        for action in self.session.actions():
            await waiter.sleep_until(action.time_ms * 1_000_000)
            for name, pos in action.axes.items():
                if pos is None:
                    continue
                if (axis := self.restim.axes.get(name)) is None:
                    continue
                axis.set(pos / 100.0)
            await self.restim.flush_axes()


if __name__ == "__main__":
    Play.run()
