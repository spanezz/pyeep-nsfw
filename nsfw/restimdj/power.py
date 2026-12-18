import logging
import abc
import math
from functools import partial
from typing import override, Callable

from pyeep.animator import PowerAnimator
from pyeep.midisynth.synth.synth import PhaseAccumulator

from .effects import Effect, EffectsBank
from .restim import Channel

#: Frame rate of volume animation in Hz
POWER_FRAME_RATE = 500


class EffectBase(Effect[float], abc.ABC):
    """
    Animation tied to a performance pad.

    It modulates a signal that oscillates between -1 and 1.
    """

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


class ConstEffect(EffectBase):
    """Constant value."""

    def __init__(
        self,
        *,
        bank: "EffectsBank[float]",
        name: str,
    ) -> None:
        super().__init__(bank=bank, name=name)

    @override
    def value(self, time_ns: int) -> float | None:
        if self.stop_requested:
            return None
        if self.pause:
            return 0
        return self.depth * 2 - 1


class PhaseAccumulationEffect(EffectBase):
    """Base for effects running on a phase accumulation synth."""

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
            return self.depth
        else:
            return -self.depth


class SineWaveEffect(PhaseAccumulationEffect):
    """Square wave with the given frequency, from -depth to +depth."""

    @override
    def power_for_phase(self) -> float:
        return self.depth * math.sin(self.pacc.phase)


class SawWaveEffect(PhaseAccumulationEffect):
    """Square wave with the given frequency, from -depth to +depth."""

    @override
    def power_for_phase(self) -> float:
        return self.depth * self.pacc.phase / (2 * math.pi)


class PowerEffectsBank(EffectsBank[float]):
    """Control power animations."""

    EFFECTS = {
        "const": partial(ConstEffect),
        "rumble": partial(
            SquareWaveEffect,
            freq=lambda f: 5 + 15 * (f + 1) / 2,
        ),
        "pulse": partial(
            SquareWaveEffect,
            freq=lambda f: 2 + 3 * (f + 1) / 2,
        ),
        "long zap": partial(
            SquareWaveEffect,
            freq=lambda f: 0.1 + (f + 1) / 2,
        ),
        "wave": partial(
            SineWaveEffect,
            freq=lambda f: 0.1 + (f + 1) / 2,
        ),
        "climb": partial(
            SawWaveEffect,
            freq=lambda f: 0.1 + (f + 1) / 2,
        ),
    }

    def __init__(self, channel: Channel) -> None:
        super().__init__(channel, "power")
        #: Volume animator
        self.animator = PowerAnimator(
            "volume", int(1_000_000_000 / POWER_FRAME_RATE)
        )

    @override
    async def animation_task(self) -> None:
        async for val in self.animator.values():
            await self.channel.set_power(val)
