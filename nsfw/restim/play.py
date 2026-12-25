import logging
import argparse
import asyncio
import datetime as dt
import time as tm
from pathlib import Path
from typing import override, Unpack

from pyeep.app.asynccmd import ApplicationAsyncCmdClientApp
from pyeep.app.base import AppEvent, BaseAppArgs
from pyeep.utils.systemd_time import parse_timespan

from nsfw.funscript.session import Session

from .restim import Restim


class NondriftingWait:
    def __init__(self) -> None:
        self.initial_ns: int = tm.monotonic_ns()

    def skip_until(self, next_time_ns: int) -> None:
        self.initial_ns -= next_time_ns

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
        self.play_task: asyncio.Task[None] | None = None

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
        self.play_task = await self.start_task(self.play())

    @override
    async def main_welcome_user(self) -> None:
        await super().main_welcome_user()

    def format_ms(self, time_ms: int) -> str:
        s = time_ms // 1_000
        return f"{s//3000:02d}:{(s//60) % 60:02d}:{s % 60:02d}"

    async def play(self, at: dt.timedelta = dt.timedelta(0)) -> None:
        start_ms = int(at / dt.timedelta(milliseconds=1))
        self.log.info("Play starts at %s", self.format_ms(start_ms))
        self.last_log = tm.time_ns()
        waiter = NondriftingWait()
        waiter.skip_until(start_ms * 1_000_000)
        for action in self.session.actions():
            seeking = action.time_ms < start_ms
            if not seeking:
                await waiter.sleep_until(action.time_ms * 1_000_000)
            for name, pos in action.axes.items():
                if pos is None:
                    continue
                if (axis := self.restim.axes.get(name)) is None:
                    continue
                axis.set(pos / 100.0)
            if not seeking:
                await self.restim.flush_axes()
                # Log current playing position
                now_ns = tm.time_ns()
                if self.last_log + 200_000_000 < now_ns:
                    self.log.info(
                        "Play %s",
                        self.format_ms(action.time_ms),
                        extra={"tag": "play_time"},
                    )
                    self.last_log = now_ns

    async def stop(self) -> None:
        if self.play_task is None:
            return
        self.log.info("Play stops")
        self.play_task.cancel()
        self.play_task = None
        self.restim.set_zeros()
        await self.restim.flush_axes()

    async def cmd_stop(self) -> None:
        """Stop playing."""
        await self.stop()

    async def cmd_seek(self, timespan: str) -> None:
        """Seek to a given timespan."""
        td = parse_timespan(timespan)
        self.log.info("Seek to %s", td)
        await self.stop()
        self.play_task = await self.start_task(self.play(at=td))


if __name__ == "__main__":
    Play.run()
