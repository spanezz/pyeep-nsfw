import logging
import abc
import math
from functools import partial
from typing import override, Callable

from pyeep.animator import PowerAnimator
from pyeep.midisynth.synth.synth import PhaseAccumulator

from .effects import Effect, EffectsBank, StoppableAnimation
from .restim import Channel

#: Frame rate of volume animation in Hz
POWER_FRAME_RATE = 500


class EffectBase(Effect[float], abc.ABC):
    """
    Animation tied to a performance pad.

    It modulates a signal that oscillates between -1 and 1.
    """

    CATEGORY = "power"

    def __init__(
        self, *, bank: "EffectsBank[float]", name: str, depth_scale: float = 1.0
    ) -> None:
        super().__init__(bank=bank, name=name)
        #: Base frequency scaling (-1 to 1)
        self.freq_scale: float = 0
        #: Base depth (0 to 1)
        self.depth: float = 0.1
        #: Scale depth by this value, when a depth of 1 would be too much
        self.depth_scale = depth_scale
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

    @override
    async def set_phase_hold(self, hold: bool) -> None:
        pass

    @override
    async def phase_stop(self) -> None:
        pass

    @override
    async def phase_save(self) -> None:
        pass

    @override
    async def phase_restore(self) -> None:
        pass

    @override
    async def phase_speed_change(self, value: int) -> None:
        pass

    @override
    async def phase_speed_change2(self, value: int) -> None:
        pass

    @override
    async def reference_angle_change(self, value: float) -> None:
        pass


class Baseline(StoppableAnimation[float]):
    """Generate a constant tick."""

    @override
    def value(self, time_ns: int) -> float | None:
        if self.stop_requested:
            return None
        return 0.0


class PhaseAccumulationEffect(EffectBase):
    """Base for effects running on a phase accumulation synth."""

    def __init__(
        self,
        *,
        bank: "EffectsBank[float]",
        name: str,
        freq: Callable[[float], float] = lambda x: x,
        depth_scale: float = 1.0,
    ) -> None:
        super().__init__(bank=bank, name=name, depth_scale=depth_scale)
        self.pacc = PhaseAccumulator(POWER_FRAME_RATE)
        #: Modifier function over the base frequency
        self.freq = freq
        self.last_time_ns: int | None = None

    @abc.abstractmethod
    def power_for_phase(self) -> float:
        """Compute the power based on the current phase."""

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
            return self.power_for_phase()
        finally:
            self.last_time_ns = time_ns


class SquareWaveEffect(PhaseAccumulationEffect):
    """Square wave with the given frequency, from -depth to +depth."""

    @override
    def power_for_phase(self) -> float:
        if math.sin(self.pacc.phase) >= 0:
            return self.depth * self.depth_scale
        else:
            return -self.depth * self.depth_scale


class SineWaveEffect(PhaseAccumulationEffect):
    """Square wave with the given frequency, from -depth to +depth."""

    @override
    def power_for_phase(self) -> float:
        return self.depth * self.depth_scale * math.sin(self.pacc.phase)


class SawWaveEffect(PhaseAccumulationEffect):
    """Square wave with the given frequency, from -depth to +depth."""

    @override
    def power_for_phase(self) -> float:
        return self.depth * self.depth_scale * self.pacc.phase / (2 * math.pi)


class PowerEffectsBank(EffectsBank[float]):
    """Control power animations."""

    EFFECTS = {
        "rumble": partial(
            SquareWaveEffect,
            freq=lambda f: 5 + 15 * (f + 1) / 2,
            depth_scale=0.2,
        ),
        "pulse": partial(
            SquareWaveEffect,
            freq=lambda f: 2 + 3 * (f + 1) / 2,
            depth_scale=0.3,
        ),
        "long zap": partial(
            SquareWaveEffect, freq=lambda f: 0.1 + (f + 1) / 2, depth_scale=0.6
        ),
        "wave": partial(
            SineWaveEffect, freq=lambda f: 0.1 + (f + 1) / 2, depth_scale=0.3
        ),
        "climb": partial(
            SawWaveEffect, freq=lambda f: 0.1 + (f + 1) / 2, depth_scale=0.3
        ),
    }

    def __init__(self, channel: Channel) -> None:
        super().__init__(channel, "power")
        #: Volume animator
        self.animator = PowerAnimator(
            "volume", int(1_000_000_000 / POWER_FRAME_RATE)
        )
        #: Baseline power
        self.baseline = Baseline(bank=self, name="baseline")
        self.baseline.start()

    @override
    async def animation_task(self) -> None:
        async for val in self.animator.values():
            await self.channel.set_power(val)
