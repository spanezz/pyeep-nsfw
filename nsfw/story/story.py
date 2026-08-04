import importlib
import importlib.util
import inspect
import logging
import pkgutil
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from __main__ import StoryPlayer


class Story:
    def __init__(self, player: "StoryPlayer") -> None:
        self.player = player
        self.chapters = [
            (name, member)
            for name, member in inspect.getmembers(self)
            if name.startswith("ch_")
        ]

    def print(self, line: list[tuple[str, str]] | None = None) -> None:
        """Print formatted text."""
        self.player.print(line)

    def tcode_percent(self, value: float) -> str:
        """Format a value from 0 to 1 as tcode value."""
        if value >= 1.0:
            ival = 99999
        else:
            ival = round(value * 100000)
        return f"{ival:05d}"

    def tcode_int(self, value: float) -> str:
        """Format a value as integer."""
        return f"{round(value)}"

    async def send_tcode(
        self, channel: str, value: str, interval: float | None = None
    ) -> None:
        await self.player.restim.send_tcode(channel, value, interval)

    async def set_pulse(
        self,
        freq: int = 700,
        width: int = 5,
        random: float = 0.1,
        rise_time: int = 10,
    ) -> None:
        """
        Set the pulse configuration.

        :param freq: pulse frequency (0, 100)
        :param width: pulse width (4, 10)
        :param random: pulse interval random, as percent (0, 1)
        :param rise_time: pulse rise time (2, 20)
        """
        await self.send_tcode("P0", self.tcode_int(freq))
        await self.send_tcode("P1", self.tcode_int(width))
        await self.send_tcode("P2", self.tcode_percent(random))
        await self.send_tcode("P3", self.tcode_int(rise_time))

    async def set_volume(
        self, value: float, interval: float | None = None
    ) -> None:
        """
        Set the volume.

        :param value: volume in percentage (0 to 1)
        :param interval: change duration time (seconds)
        """
        await self.send_tcode("V0", self.tcode_percent(value), interval)

    async def set_carrier(
        self, value: int = 700, interval: float | None = None
    ) -> None:
        """
        Set the carrier frequency

        :param value: frequency in Hz
        :param interval: change duration time (seconds)
        """
        await self.send_tcode("C0", self.tcode_int(value), interval)

    async def set_position(
        self, alpha: float, beta: float, interval: float | None = None
    ) -> None:
        """
        Set the (alpha, beta) position.

        :param alpha: alpha position from 0 to 1
        :param beta: beta position from 0 to 1
        """
        await self.send_tcode("L0", self.tcode_percent(alpha), interval)
        await self.send_tcode("L1", self.tcode_percent(beta), interval)

    @classmethod
    def stories(cls) -> list[tuple[str, "type[Story]"]]:
        """List available story names."""
        res: list[tuple[str, "type[Story]"]] = []
        for modinfo in pkgutil.iter_modules(
            path=[Path(__file__).parent.as_posix()]
        ):
            spec = importlib.util.find_spec("nsfw.story." + modinfo.name)
            if spec is None:
                continue

            assert spec.loader is not None
            mod = importlib.util.module_from_spec(spec)
            try:
                spec.loader.exec_module(mod)
            except Exception as e:
                logging.error(
                    "%s: could not initialize module %s",
                    spec.origin,
                    mod.__name__,
                    exc_info=e,
                )
                continue

            for name, member in inspect.getmembers(mod):
                if member is Story:
                    continue
                if not inspect.isclass(member):
                    continue
                if issubclass(member, Story):
                    res.append((f"{modinfo.name}.{name}", member))
        return res
