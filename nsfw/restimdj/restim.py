import csv
import math
import time as tm
import datetime as dt
from typing import NamedTuple, Any, override

import numpy

from nsfw.restim.restim import Restim


class PolarPos(NamedTuple):
    """Polar position in a standard unit circle."""

    #: Angle in radians
    phi: float
    #: Radius (from 0 to 1)
    r: float

    def to_coords(self) -> tuple[float, float]:
        """Convert to cartesian coordinates [-1 to 1]."""
        return (
            self.r * math.sin(self.phi),
            self.r * math.cos(self.phi),
        )

    @override
    def __add__(self, o: Any) -> "PolarPos":
        if not isinstance(o, PolarPos):
            return NotImplemented
        return o
        # Various other experiments
        # if self.r == 0.0:
        #     return o
        # # From https://math.stackexchange.com/questions/1365622/adding-two-polar-vectors
        # r = math.sqrt(
        #     self.r**2 + o.r**2 + 2 * self.r * o.r * math.cos(o.phi - self.phi)
        # )
        # phi = self.phi + math.atan2(
        #     o.r * math.sin(o.phi - self.phi),
        #     self.r + o.r * (math.cos(o.phi - self.phi)),
        # )
        # return PolarPos(phi % 2 * math.pi, numpy.clip(r, 0, 1))
        # # return PolarPos(self.phi, numpy.clip((self.r + o.r) / 2, 0, 1))

    @override
    def __mul__(self, o: Any) -> "PolarPos":
        if not isinstance(o, (int, float)):
            return NotImplemented
        return PolarPos(self.phi, self.r * o)


class Mixer:
    """Send parameter change commands to restim."""

    def __init__(self, restim: Restim, *, channels: int) -> None:
        self.channels = channels
        self.session_start = tm.time_ns()
        self.restim = restim
        now = dt.datetime.now(dt.UTC)
        self.logfile = open(f"{now:%Y%m%d-%H%M%S}-session.csv", "wt")
        self.csvout = csv.writer(self.logfile)
        self.channel_coords = numpy.full((2, channels), 0.5)
        self.channel_volume = numpy.zeros(channels)

    @property
    def timestamp(self) -> int:
        """Return the number of nanoseconds since the session start."""
        return tm.time_ns() - self.session_start

    async def start(self) -> None:
        await self.set_alpha_beta(0.5, 0.5)
        await self.set_volume(0)

    async def set_alpha_beta(self, alpha: float, beta: float) -> None:
        ts = self.timestamp
        await self.restim.send_tcode_alpha_beta(alpha, beta)
        self.csvout.writerow([ts, "a", alpha])
        self.csvout.writerow([ts, "b", beta])

    async def set_volume(self, volume: float) -> None:
        ts = self.timestamp
        await self.restim.send_tcode_volume(volume)
        self.csvout.writerow([ts, "v", volume])

    async def set_channel_polar(
        self, channel: "Channel", value: PolarPos
    ) -> None:
        alpha, beta = value.to_coords()
        self.channel_coords[channel.channel] = [alpha, beta]
        mixed_alpha, mixed_beta = numpy.sum(self.channel_coords, axis=0)
        await self.set_alpha_beta(0.5 + mixed_alpha / 2, 0.5 + mixed_beta / 2)

    async def set_channel_volume(
        self, channel: "Channel", volume: float
    ) -> None:
        self.channel_volume[channel.channel] = volume
        mixed_volume = numpy.sum(self.channel_volume)
        await self.set_volume(mixed_volume)


class Channel:
    """Manage the output of a deck control."""

    def __init__(self, mixer: Mixer, *, name: str, channel: int) -> None:
        self.name = name
        self.channel = channel
        self.mixer = mixer
        #: Mixxing weight (0: channel is off, 1: full power)
        self.power: float = 1.0
        self.pause: bool = False
        self.base_volume: float = 0.0
        self.last_polar: PolarPos | None = None
        self.last_volume: float | None = None

    async def set_pause(self, pause: bool) -> None:
        self.pause = pause

    async def set_polar(self, value: PolarPos) -> None:
        adjusted = value * self.power
        if adjusted == self.last_polar:
            return
        self.last_polar = adjusted
        await self.mixer.set_channel_polar(self, adjusted)

    async def set_power(self, power: float) -> None:
        """Power oscillates betweewn -1 and 1."""
        if self.pause:
            volume = 0
        else:
            volume = numpy.clip(self.base_volume * (1 + power) / 2, 0, 1)
        adjusted = volume * self.power
        if adjusted == self.last_volume:
            return
        self.last_volume = adjusted
        await self.mixer.set_channel_volume(self, adjusted)
