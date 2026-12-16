import logging
import abc
import math
from functools import partial
from typing import override, Callable

import numpy

from pyeep.models.animation import Animation
from pyeep.animator import PowerAnimator
from pyeep.midisynth.synth.synth import PhaseAccumulator

from . import events
from .effects import Effect, EffectsBank
from .restim import DeckOutput

#: Frame rate of volume animation in Hz
POWER_FRAME_RATE = 500


class BaseVolumeAnimation(Animation[float]):
    """Constant base value for volume."""

    def __init__(self, value: float = 0.0) -> None:
        self.base = value

    @override
    def value(self, time_ns: int) -> float | None:
        return self.base

    def set_value(self, value: float) -> None:
        self.base = value


class EffectBase(Effect[float], abc.ABC):
    """Animation tied to a performance pad."""

    CATEGORY = "power"

    def __init__(self, *, bank: "EffectsBank[float]", name: str) -> None:
        super().__init__(bank=bank, name=name)
        #: Base frequency scaling (-1 to 1)
        self.freq_scale: float = 0
        #: Base depth (0 to 1)
        self.depth: float = 0.1
        #: If True, everything is paused
        self.pause: bool = False

    @override
    async def set_pause(self, pause: bool) -> None:
        self.pause = pause

    @override
    async def set_tempo(self, value: float) -> None:
        self.freq_scale = value
        self.log.info(
            "%s: set power modulation freqency scale to %.2f", self.name, value
        )

    @override
    async def set_gain(self, value: float) -> None:
        self.depth = value
        self.log.info(
            "%s: set power modulation depth to %.2f", self.name, value
        )


class SquareWaveEffect(EffectBase):
    """Square wave with the given frequency, from -depth to +depth."""

    def __init__(
        self,
        *,
        bank: "EffectsBank[float]",
        name: str,
        freq: Callable[[float], float] = lambda x: x,
    ) -> None:
        super().__init__(bank=bank, name=name)
        self.pacc = PhaseAccumulator(POWER_FRAME_RATE)
        #: Modifier function over the base frequency
        self.freq = freq
        self.last_time_ns: int | None = None

    @override
    def value(self, time_ns: int) -> float | None:
        if self.stop_requested:
            return None
        try:
            if self.last_time_ns is None:
                return 0
            if self.pause:
                return 0
            elapsed = time_ns - self.last_time_ns
            frames = int(round(elapsed * POWER_FRAME_RATE / 1_000_000_000))
            freq = self.freq(self.freq_scale)
            self.pacc.advance(frames, freq)
            depth = self.depth
            return depth * numpy.sign(math.sin(self.pacc.phase)) / 2
        finally:
            self.last_time_ns = time_ns


class SineWaveEffect(EffectBase):
    """Square wave with the given frequency, from -depth to +depth."""

    def __init__(
        self,
        *,
        bank: "EffectsBank[float]",
        name: str,
        freq: Callable[[float], float] = lambda x: x,
    ) -> None:
        super().__init__(bank=bank, name=name)
        self.pacc = PhaseAccumulator(POWER_FRAME_RATE)
        #: Modifier function over the base frequency
        self.freq = freq
        self.last_time_ns: int | None = None

    @override
    def value(self, time_ns: int) -> float | None:
        if self.stop_requested:
            return None
        try:
            if self.last_time_ns is None:
                return 0
            if self.pause:
                return 0
            elapsed = time_ns - self.last_time_ns
            frames = int(round(elapsed * POWER_FRAME_RATE / 1_000_000_000))
            freq = self.freq(self.freq_scale)
            self.pacc.advance(frames, freq)
            depth = self.depth
            return depth * math.sin(self.pacc.phase) / 2
        finally:
            self.last_time_ns = time_ns


class SawWaveEffect(EffectBase):
    """Square wave with the given frequency, from -depth to +depth."""

    def __init__(
        self,
        *,
        bank: "EffectsBank[float]",
        name: str,
        freq: Callable[[float], float] = lambda x: x,
    ) -> None:
        super().__init__(bank=bank, name=name)
        self.pacc = PhaseAccumulator(POWER_FRAME_RATE)
        #: Modifier function over the base frequency
        self.freq = freq
        self.last_time_ns: int | None = None

    @override
    def value(self, time_ns: int) -> float | None:
        if self.stop_requested:
            return None
        try:
            if self.last_time_ns is None:
                return 0
            if self.pause:
                return 0
            elapsed = time_ns - self.last_time_ns
            frames = int(round(elapsed * POWER_FRAME_RATE / 1_000_000_000))
            freq = self.freq(self.freq_scale)
            self.pacc.advance(frames, freq)
            depth = self.depth
            return depth * self.pacc.phase / (2 * math.pi)
        finally:
            self.last_time_ns = time_ns


class PowerEffectsBank(EffectsBank[float]):
    """Control power animations."""

    EFFECTS = {
        "1": partial(
            SquareWaveEffect,
            freq=lambda f: 5 + 15 * (f + 1) / 2,
        ),  # name="rumble",
        "2": partial(
            SquareWaveEffect,
            freq=lambda f: 2 + 3 * (f + 1) / 2,
        ),  # name="pulse",
        "3": partial(
            SquareWaveEffect,
            freq=lambda f: 0.1 + (f + 1) / 2,
        ),  # name="long zap",
        "4": partial(
            SineWaveEffect,
            freq=lambda f: 0.1 + (f + 1) / 2,
        ),  # name="wave",
        "5": partial(
            SawWaveEffect,
            freq=lambda f: 0.1 + (f + 1) / 2,
        ),  # name="wave",
    }

    def __init__(self, output: DeckOutput) -> None:
        super().__init__(output, "power")
        #: Base volume
        self.base = BaseVolumeAnimation()
        #: Volume animator
        self.animator = PowerAnimator(
            "volume", int(1_000_000_000 / POWER_FRAME_RATE)
        )
        self.animator.add_at_next_tick(self.base)

    @override
    async def animation_task(self) -> None:
        async for val in self.animator.values():
            await self.output.set_volume(val)

    # TODO: currently unhandled
    # @override
    # async def on_event(self, evt: events.Deck) -> bool:
    #     if await super().on_event(evt):
    #         return True
    #     match evt:
    #         case events.DeckValue():
    #             match evt.name:
    #                 case "volume":
    #                     self.log.info("Set volume to %f", evt.value)
    #                     self.base.set_value(evt.value)
    #                     return True
    #     return False
