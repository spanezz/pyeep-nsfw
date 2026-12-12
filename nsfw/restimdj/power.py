import logging
import abc
import logging
import math
from functools import partial
from typing import NamedTuple, override, Unpack, Self, Any, Callable

import numpy

from pyeep.models.animation import Animation
from pyeep.animator import Animator, PowerAnimator
from pyeep.midisynth.synth.synth import PhaseAccumulator

from . import events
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


class PerformancePadAnimationTunables:
    """Common tunables for performance pad animations."""

    def __init__(self) -> None:
        #: Base frequency scaling (-1 to 1)
        self.freq_scale: float = 0
        #: Base depth (0 to 1)
        self.depth: float = 0.1


class PerformancePadAnimation(Animation[float], abc.ABC):
    """Animation tied to a performance pad."""

    def __init__(self, params: PerformancePadAnimationTunables) -> None:
        self.params = params
        self.stop_requested: bool = False

    def stop(self) -> None:
        self.stop_requested = True


class SquareWaveAnimation(PerformancePadAnimation):
    """Square wave with the given frequency, from -depth to +depth."""

    def __init__(
        self,
        *,
        params: PerformancePadAnimationTunables,
        name: str,
        freq: Callable[[float], float] = lambda x: x,
    ) -> None:
        super().__init__(params)
        self.pacc = PhaseAccumulator(POWER_FRAME_RATE)
        self.name = name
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
            freq = self.freq(self.params.freq_scale)
            self.pacc.advance(frames, freq)
            depth = self.params.depth
            return depth * numpy.sign(math.sin(self.pacc.phase)) / 2
        finally:
            self.last_time_ns = time_ns


class SineWaveAnimation(PerformancePadAnimation):
    """Square wave with the given frequency, from -depth to +depth."""

    def __init__(
        self,
        *,
        params: PerformancePadAnimationTunables,
        name: str,
        freq: Callable[[float], float] = lambda x: x,
    ) -> None:
        super().__init__(params)
        self.pacc = PhaseAccumulator(POWER_FRAME_RATE)
        self.name = name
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
            freq = self.freq(self.params.freq_scale)
            self.pacc.advance(frames, freq)
            depth = self.params.depth
            return depth * math.sin(self.pacc.phase) / 2
        finally:
            self.last_time_ns = time_ns


PERFORMANCE_PAD_ANIMATION_BANKS: list[
    list[
        Callable[[PerformancePadAnimationTunables], PerformancePadAnimation]
        | None
    ]
] = [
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
        # TODO: replace with a sine wave
        partial(
            SineWaveAnimation,
            name="wave",
            freq=lambda f: 0.1 + (f + 1) / 2,
        ),
        None,
        None,
        None,
        None,
    ],
    [None] * 8,
    [None] * 8,
    [None] * 8,
]


class PowerAnimations:
    """Control power animations."""

    def __init__(self, output: DeckOutput, log: logging.Logger) -> None:
        self.log = log
        self.output = output
        #: Paused state
        self.pause: bool = False
        #: Current animation, reacting to deck events
        self.current: Animation[float] | None = None
        #: Active animations, by performance pad tab
        self.active: list[list[Animation[float] | None]] = [
            [None] * 8,
            [None] * 8,
            [None] * 8,
            [None] * 8,
        ]
        self.performance_pad_animation_tunables = (
            PerformancePadAnimationTunables()
        )
        #: Base volume
        self.base = BaseVolumeAnimation()
        #: Volume animator
        self.volume_animator = PowerAnimator(
            "volume", int(1_000_000_000 / POWER_FRAME_RATE)
        )
        self.volume_animator.add_at_next_tick(self.base)

    async def animation_task(self) -> None:
        async for val in self.volume_animator.values():
            if self.pause:
                await self.output.set_volume(0)
            else:
                await self.output.set_volume(val)

    async def set_pause(self, on: bool) -> None:
        self.pause = on

    async def set_current(self, tab: int, pad: int, current: bool) -> None:
        """
        Set the current animation.

        The current animation reacts to controls for tuning.
        """

    async def set_active(self, tab: int, pad: int, active: bool) -> None:
        """Turn an animation on or off."""
        if (old := self.active[tab - 1][pad - 1]) is not None:
            old.stop()
            self.active[tab - 1][pad - 1] = None
            self.log.info("Animation %s stopped", old)
            if self.current == old:
                self.current = None

        if active:
            animation_bank = PERFORMANCE_PAD_ANIMATION_BANKS[tab - 1]
            animation_cls = animation_bank[pad - 1]
            if animation_cls is None:
                self.log.info("No animation for tab %d pad %d", tab, pad)
            else:
                animation = animation_cls(
                    params=self.performance_pad_animation_tunables
                )
                self.volume_animator.add_at_next_tick(animation)
                self.active[tab - 1][pad - 1] = animation
                self.current = animation
                self.log.info("Animation %s started", animation)

    async def on_event(self, evt: events.DJ) -> bool:
        match evt:
            case events.DeckValue():
                match evt.name:
                    case "volume":
                        self.log.info("Set volume to %f", evt.value)
                        self.base.set_value(evt.value)
                        return True
                    case "trim":
                        self.performance_pad_animation_tunables.depth = (
                            evt.value
                        )
                        self.log.info(
                            "Set power modulation depth to %.2f", evt.value
                        )
                        return True
                    case "tempo":
                        self.performance_pad_animation_tunables.freq_scale = (
                            evt.value
                        )
                        self.log.info(
                            "Set power modulation freqency scale to %.2f",
                            evt.value,
                        )
                        return True
            case events.PerformancePad():
                self.log.info("performance pad %s", evt)
                if evt.shift:
                    self.log.info("set current %s", evt)
                    await self.set_current(evt.tab, evt.pad, evt.on)
                else:
                    await self.set_active(evt.tab, evt.pad, evt.on)
                for _, animation in self.volume_animator.animations.animations:
                    self.log.info("Current animations: %s", animation)
                return True
        return False
