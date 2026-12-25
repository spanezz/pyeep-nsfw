import asyncio
import math
from typing import NamedTuple, Any, override, Unpack

import numpy

from pyeep.nodes.component import Component, ComponentArgs
from .restim import Restim
from .sessions import Sessions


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


class Mixer(Component):
    """Send parameter change commands to restim."""

    def __init__(
        self, restim: Restim, *, channels: int, **kwargs: Unpack[ComponentArgs]
    ) -> None:
        super().__init__(**kwargs)
        self.sessions = Sessions()
        self.channels = channels
        self.restim = restim
        self.session_writer = self.sessions.create()
        self.channel_coords = numpy.zeros((channels, 2))
        self.channel_volume = numpy.zeros(channels)
        self.alpha = self.restim.axes["alpha"]
        self.beta = self.restim.axes["beta"]
        self.volume = self.restim.axes["volume"]

    @override
    async def shutdown(self) -> None:
        self.session_writer.close()
        await super().shutdown()

    @override
    async def init(self) -> None:
        await super().init()

    @override
    async def main(self) -> None:
        await asyncio.Event().wait()

    async def set_alpha_beta(self, alpha: float, beta: float) -> None:
        try:
            self.alpha.set(alpha)
            self.beta.set(beta)
            await self.restim.flush_axes()
        finally:
            self.session_writer.append(a=alpha, b=beta)

    async def set_volume(self, volume: float) -> None:
        try:
            self.volume.set(volume)
        finally:
            self.session_writer.append(v=volume)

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
        self.pause: bool = False
        #: Mixxing weight (0: channel is off, 1: full power)
        self.power: float = 1.0
        #: Minimum baseline volume
        self.base_power: float = 0.0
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
            volume = (
                # Compose base volume and power, remap from 0 to 1
                numpy.clip(self.base_power + power, 0, 1)
                # Dim using the crossfader
                * self.power
            )
        if volume == self.last_volume:
            return
        self.last_volume = volume
        await self.mixer.set_channel_volume(self, volume)
