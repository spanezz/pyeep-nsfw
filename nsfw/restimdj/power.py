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
from .animation import PerformancePadAnimation, PadAnimations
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


class AnimationBase(PerformancePadAnimation[float], abc.ABC):
    """Animation tied to a performance pad."""

    CATEGORY = "power"

    def __init__(self, name: str) -> None:
        super().__init__(name)
        #: Base frequency scaling (-1 to 1)
        self.freq_scale: float = 0
        #: Base depth (0 to 1)
        self.depth: float = 0.1

    @override
    async def on_event(self, evt: events.Deck) -> bool:
        match evt:
            case events.DeckValue():
                match evt.name:
                    case "trim":
                        self.depth = evt.value
                        self.log.info(
                            "%s: set power modulation depth to %.2f",
                            self.name,
                            evt.value,
                        )
                        return True
                    case "tempo":
                        self.freq_scale = evt.value
                        self.log.info(
                            "%s: set power modulation freqency scale to %.2f",
                            self.name,
                            evt.value,
                        )
                        return True
        return False


class SquareWaveAnimation(AnimationBase):
    """Square wave with the given frequency, from -depth to +depth."""

    def __init__(
        self,
        *,
        name: str,
        freq: Callable[[float], float] = lambda x: x,
    ) -> None:
        super().__init__(name)
        self.pacc = PhaseAccumulator(POWER_FRAME_RATE)
        #: Modifier function over the base frequency
        self.freq = freq
        self.last_time_ns: int | None = None

    @override
    def __str__(self) -> str:
        return self.name

    @override
    def value(self, time_ns: int) -> float | None:
        if self.stop_requested:
            return None
        try:
            if self.last_time_ns is None:
                return 0
            elapsed = time_ns - self.last_time_ns
            frames = int(round(elapsed * POWER_FRAME_RATE / 1_000_000_000))
            freq = self.freq(self.freq_scale)
            self.pacc.advance(frames, freq)
            depth = self.depth
            return depth * numpy.sign(math.sin(self.pacc.phase)) / 2
        finally:
            self.last_time_ns = time_ns


class SineWaveAnimation(AnimationBase):
    """Square wave with the given frequency, from -depth to +depth."""

    def __init__(
        self,
        *,
        name: str,
        freq: Callable[[float], float] = lambda x: x,
    ) -> None:
        super().__init__(name)
        self.pacc = PhaseAccumulator(POWER_FRAME_RATE)
        #: Modifier function over the base frequency
        self.freq = freq
        self.last_time_ns: int | None = None

    @override
    def __str__(self) -> str:
        return self.name

    @override
    def value(self, time_ns: int) -> float | None:
        if self.stop_requested:
            return None
        try:
            if self.last_time_ns is None:
                return 0
            elapsed = time_ns - self.last_time_ns
            frames = int(round(elapsed * POWER_FRAME_RATE / 1_000_000_000))
            freq = self.freq(self.freq_scale)
            self.pacc.advance(frames, freq)
            depth = self.depth
            return depth * math.sin(self.pacc.phase) / 2
        finally:
            self.last_time_ns = time_ns


class SawWaveAnimation(AnimationBase):
    """Square wave with the given frequency, from -depth to +depth."""

    def __init__(
        self,
        *,
        name: str,
        freq: Callable[[float], float] = lambda x: x,
    ) -> None:
        super().__init__(name)
        self.pacc = PhaseAccumulator(POWER_FRAME_RATE)
        #: Modifier function over the base frequency
        self.freq = freq
        self.last_time_ns: int | None = None

    @override
    def __str__(self) -> str:
        return self.name

    @override
    def value(self, time_ns: int) -> float | None:
        if self.stop_requested:
            return None
        try:
            if self.last_time_ns is None:
                return 0
            elapsed = time_ns - self.last_time_ns
            frames = int(round(elapsed * POWER_FRAME_RATE / 1_000_000_000))
            freq = self.freq(self.freq_scale)
            self.pacc.advance(frames, freq)
            depth = self.depth
            return depth * self.pacc.phase / (2 * math.pi)
        finally:
            self.last_time_ns = time_ns


class PowerAnimations(PadAnimations[float]):
    """Control power animations."""

    ANIMATION_BANKS = [
        [None] * 8,
        [
            partial(
                SquareWaveAnimation,
                name="rumble",
                freq=lambda f: 5 + 15 * (f + 1) / 2,
            ),
            partial(
                SquareWaveAnimation,
                name="pulse",
                freq=lambda f: 2 + 3 * (f + 1) / 2,
            ),
            partial(
                SquareWaveAnimation,
                name="long zap",
                freq=lambda f: 0.1 + (f + 1) / 2,
            ),
            partial(
                SineWaveAnimation,
                name="wave",
                freq=lambda f: 0.1 + (f + 1) / 2,
            ),
            partial(
                SawWaveAnimation,
                name="wave",
                freq=lambda f: 0.1 + (f + 1) / 2,
            ),
            None,
            None,
            None,
        ],
        [None] * 8,
        [None] * 8,
    ]

    def __init__(self, output: DeckOutput) -> None:
        super().__init__(output, "power")
        #: Paused state
        self.pause: bool = False
        #: Base volume
        self.base = BaseVolumeAnimation()
        #: Volume animator
        self.animator = PowerAnimator(
            "volume", int(1_000_000_000 / POWER_FRAME_RATE)
        )
        self.animator.add_at_next_tick(self.base)
        self.my_tabs.add(2)

    async def animation_task(self) -> None:
        async for val in self.animator.values():
            if self.pause:
                await self.output.set_volume(0)
            else:
                await self.output.set_volume(val)

    @override
    async def set_pause(self, on: bool) -> None:
        self.pause = on

    @override
    async def on_event(self, evt: events.Deck) -> bool:
        if await super().on_event(evt):
            return True
        match evt:
            case events.DeckValue():
                match evt.name:
                    case "volume":
                        self.log.info("Set volume to %f", evt.value)
                        self.base.set_value(evt.value)
                        return True
                    case "trim" | "tempo":
                        return await self.on_animation_event(evt)
        return False
