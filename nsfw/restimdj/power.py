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


class PerformancePadAnimation(Animation[float], abc.ABC):
    """Animation tied to a performance pad."""

    def __init__(self, name: str) -> None:
        self.log = logging.getLogger(f"animations.power.{name}")
        self.name = name
        #: Base frequency scaling (-1 to 1)
        self.freq_scale: float = 0
        #: Base depth (0 to 1)
        self.depth: float = 0.1
        self.stop_requested: bool = False

    def stop(self) -> None:
        self.stop_requested = True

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


class SquareWaveAnimation(PerformancePadAnimation):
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


class SineWaveAnimation(PerformancePadAnimation):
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


class SawWaveAnimation(PerformancePadAnimation):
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


PERFORMANCE_PAD_ANIMATION_BANKS: list[
    list[Callable[[], PerformancePadAnimation] | None]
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
    [None] * 8,
]


class PowerAnimations:
    """Control power animations."""

    def __init__(self, output: DeckOutput, log: logging.Logger) -> None:
        self.log = log
        self.output = output
        #: Paused state
        self.pause: bool = False
        #: Active animations, by performance pad tab
        self.active: list[list[Animation[float] | None]] = [
            [None] * 8,
            [None] * 8,
            [None] * 8,
            [None] * 8,
        ]
        #: Currently selected animations
        self.selected: set[Animation[float]] = set()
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

    async def set_animation(
        self, tab: int, pad: int, active: bool, selected: bool
    ) -> None:
        """Turn an animation on or off."""
        current = self.active[tab - 1][pad - 1]

        if current and not active:
            assert isinstance(current, PerformancePadAnimation)
            current.stop()
            self.active[tab - 1][pad - 1] = None
            self.log.info("Animation %s stopped", current)
        elif active and not current:
            animation_bank = PERFORMANCE_PAD_ANIMATION_BANKS[tab - 1]
            animation_cls = animation_bank[pad - 1]
            if animation_cls is None:
                self.log.info("No animation for tab %d pad %d", tab, pad)
            else:
                current = animation_cls()
                self.volume_animator.add_at_next_tick(current)
                self.active[tab - 1][pad - 1] = current
                self.log.info("Animation %s started", current)

        if current:
            if selected:
                self.selected.add(current)
            else:
                self.selected.discard(current)

    async def on_animation_event(self, evt: events.Deck) -> bool:
        handled: bool = False
        for animation in self.selected:
            handled = await animation.on_event(evt) or handled
        return handled

    async def on_event(self, evt: events.DJ) -> bool:
        match evt:
            case events.DeckValue():
                match evt.name:
                    case "volume":
                        self.log.info("Set volume to %f", evt.value)
                        self.base.set_value(evt.value)
                        return True
                    case "trim" | "tempo":
                        return await self.on_animation_event(evt)
            case events.PerformancePad():
                self.log.info("performance pad %s", evt)
                await self.set_animation(
                    evt.tab, evt.pad, evt.active, evt.selected
                )
                for _, animation in self.volume_animator.animations.animations:
                    if isinstance(animation, PerformancePadAnimation):
                        if not animation.stop_requested:
                            self.log.info("Active animation: %s", animation)
                return True
        return False
