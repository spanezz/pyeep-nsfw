import abc
import math
from functools import partial
from typing import NamedTuple, override, Any

import numpy

from pyeep.models.animation import Animations
from pyeep.animator import Animator
from pyeep.midisynth.synth.synth import PhaseAccumulator

from . import events
from .restim import DeckOutput
from .effects import Effect, EffectsBank

#: Frame rate of polar animation in Hz
POLAR_FRAME_RATE = 20


class PolarPos(NamedTuple):
    """Polar position in a standard unit circle."""

    #: Angle in radians
    phi: float
    #: Radius (from 0 to 1)
    r: float

    def to_coords(self) -> tuple[float, float]:
        """Convert to restm coordinates."""
        return (
            0.5 + self.r * math.sin(self.phi) / 2,
            0.5 + self.r * math.cos(self.phi) / 2,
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


class AlphaBetaAnimations(Animations[PolarPos]):
    """Mix multiple polar coordinate animations."""

    def __init__(self) -> None:
        super().__init__(zero=PolarPos(0.0, 0.0))


class AlphaBetaAnimator(Animator[PolarPos]):
    """Animation for (alpha, beta) sequences."""

    @override
    def get_animations(self) -> AlphaBetaAnimations:
        return AlphaBetaAnimations()


class EffectBase(Effect[PolarPos], abc.ABC):
    """Polar position effect."""

    CATEGORY = "polar"

    def __init__(
        self,
        *,
        bank: "EffectsBank[PolarPos]",
        name: str,
        freq: float = 0.3,
        r: float = 1.0,
    ) -> None:
        super().__init__(bank=bank, name=name)
        #: Phase accumulator
        self.pacc = PhaseAccumulator(POLAR_FRAME_RATE)
        #: If True, rotation is paused
        self.hold: bool = False
        #: If True, everything is paused
        self.pause: bool = False
        #: Frequency in Hz
        self.freq = freq
        #: Circle radius
        self.r = r
        #: Time of the last animation tick, or None at the start
        self.last_time_ns: int | None = None
        #: Saved phi value for cue button
        self.cue_phi: float = 0.0

    @property
    def phi(self) -> float:
        return self.pacc.phase

    def set_phi(self, phi: float) -> None:
        self.pacc.set(phi)

    @override
    async def set_pause(self, pause: bool) -> None:
        self.pause = pause

    @override
    async def set_tempo(self, value: float) -> None:
        # TODO: not yet mapped
        pass

    @override
    async def set_gain(self, value: float) -> None:
        self.r = value
        self.log.info("%s: set radius to %.2f", self.name, value)

    def set_r(self, r: float) -> None:
        self.r = r

    @override
    async def set_phase_hold(self, hold: bool) -> None:
        self.hold = hold

    @override
    async def phase_stop(self) -> None:
        self.freq = 0

    @override
    async def phase_save(self) -> None:
        self.cue_phi = self.phi
        self.log.info("angle saved for cue button")

    @override
    async def phase_restore(self) -> None:
        self.set_phi(self.cue_phi)
        self.log.info("angle restored by cue button")

    @abc.abstractmethod
    def make_value(self) -> PolarPos:
        """Return the animation value from the current parameters."""

    @override
    def value(self, time_ns: int) -> PolarPos | None:
        if self.stop_requested:
            return None
        try:
            if self.last_time_ns is None:
                return self.make_value()

            if self.hold or self.pause:
                return self.make_value()

            # Time elapsed since the last call, in nanoseconds
            elapsed = time_ns - self.last_time_ns
            frames = int(round(elapsed * POLAR_FRAME_RATE / 1_000_000_000))
            self.pacc.advance(frames, self.freq)
            return self.make_value()
        finally:
            self.last_time_ns = time_ns


class CircleEffect(EffectBase):
    """Move along a circle."""

    @override
    async def phase_speed_change(self, value: int) -> None:
        self.set_phi(self.phi + value / 720 * 2 * math.pi)

    @override
    async def phase_speed_change2(self, value: int, shift: bool) -> None:
        if shift:
            self.r = numpy.clip(self.r + value / 360, 0, 1)
        else:
            self.freq += value / 720

    @override
    def make_value(self) -> PolarPos:
        return PolarPos(self.pacc.phase, self.r)


class RadiusEffect(EffectBase):
    """Move back and forth among the radius."""

    def __init__(
        self,
        bank: "EffectsBank[PolarPos]",
        name: str,
        freq: float = 0.3,
        r: float = 1.0,
    ) -> None:
        super().__init__(bank=bank, name=name, freq=freq, r=r)
        self.angle: float = math.pi / 2

    @override
    async def phase_speed_change(self, value: int) -> None:
        pass

    @override
    async def phase_speed_change2(self, value: int, shift: bool) -> None:
        if shift:
            self.angle += value / 720
        else:
            self.freq += value / 720
            if self.freq < 0:
                self.freq = 0

    @override
    def make_value(self) -> PolarPos:
        return PolarPos(
            self.angle, self.r * (1 + math.sin(self.pacc.phase)) / 2
        )


class PolarEffectsBank(EffectsBank[PolarPos]):
    """Control polar animations."""

    EFFECTS = {
        "1": CircleEffect,  # name="circle"
        "2": RadiusEffect,  # name="radius"
    }

    def __init__(self, output: DeckOutput) -> None:
        super().__init__(output, "polar")
        #: Polar coordinates animator
        self.animator = AlphaBetaAnimator(
            "polar", int(1_000_000_000 / POLAR_FRAME_RATE)
        )

    @override
    async def animation_task(self) -> None:
        async for val in self.animator.values():
            alpha, beta = val.to_coords()
            await self.output.set_alpha_beta(alpha, beta)
