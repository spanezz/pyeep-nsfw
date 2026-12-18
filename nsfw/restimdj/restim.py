import csv
import statistics
import time as tm
import datetime as dt
from collections import defaultdict

import numpy

from nsfw.restim.restim import Restim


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

    async def set_channel_alpha_beta(
        self, channel: "Channel", alpha: float, beta: float
    ) -> None:
        self.channel_coords[channel.channel] = [alpha, beta]
        mixed_alpha, mixed_beta = self.channel_coords.mean(axis=0)
        await self.set_alpha_beta(mixed_alpha, mixed_beta)

    async def set_channel_volume(
        self, channel: "Channel", volume: float
    ) -> None:
        self.channel_volume[channel.channel] = volume
        mixed_volume = self.channel_volume.mean()
        await self.set_volume(mixed_volume)


class Channel:
    """Manage the output of a deck control."""

    def __init__(self, mixer: Mixer, *, name: str, channel: int) -> None:
        self.name = name
        self.channel = channel
        self.mixer = mixer
        self.pause: bool = False
        self.base_volume: float = 0.0
        self.last_alpha: float | None = None
        self.last_beta: float | None = None
        self.last_volume: float | None = None

    async def set_pause(self, pause: bool) -> None:
        self.pause = pause

    async def set_alpha_beta(self, alpha: float, beta: float) -> None:
        if alpha == self.last_alpha and beta == self.last_beta:
            return
        self.last_alpha = alpha
        self.last_beta = beta
        await self.mixer.set_channel_alpha_beta(self, alpha, beta)

    async def set_power(self, power: float) -> None:
        """Power oscillates betweewn -1 and 1."""
        if self.pause:
            volume = 0
        else:
            volume = numpy.clip(self.base_volume * (1 + power) / 2, 0, 1)
        if volume == self.last_volume:
            return
        self.last_volume = volume
        await self.mixer.set_channel_volume(self, volume)
