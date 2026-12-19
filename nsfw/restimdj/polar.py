import abc
import math
from functools import partial
from typing import override

import numpy

from pyeep.models.animation import Animations
from pyeep.animator import Animator
from pyeep.midisynth.synth.synth import PhaseAccumulator

from .restim import Channel, PolarPos
from .effects import Effect, EffectsBank

#: Frame rate of polar animation in Hz
POLAR_FRAME_RATE = 20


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
        reference_angle: float = math.pi / 2,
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
        #: Angle of rotation of reference frame (radians)
        self.reference_angle: float = reference_angle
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

    @override
    async def reference_angle_change(self, value: float) -> None:
        self.reference_angle += value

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
    async def phase_speed_change2(self, value: int) -> None:
        # if shift:
        #    self.r = numpy.clip(self.r + value / 360, 0, 1)
        # else:
        self.freq += value / 720

    @override
    def make_value(self) -> PolarPos:
        return PolarPos(
            (self.reference_angle + self.pacc.phase) % (2 * math.pi), self.r
        )


class ArcEffect(EffectBase):
    """Move clockwise along an arc."""

    def __init__(
        self,
        *,
        bank: "EffectsBank[PolarPos]",
        name: str,
        freq: float = 0.3,
        r: float = 1.0,
        reference_angle: float = math.pi / 2,
        arc_length: float = 1 / 3,
        clockwise: bool = True,
    ) -> None:
        super().__init__(
            bank=bank,
            name=name,
            freq=freq,
            r=r,
            reference_angle=reference_angle,
        )
        self.arc_length = arc_length
        self.clockwise = clockwise

    @override
    async def phase_speed_change(self, value: int) -> None:
        self.set_phi(self.phi + value / 720 * 2 * math.pi)

    @override
    async def phase_speed_change2(self, value: int) -> None:
        # if shift:
        #    self.r = numpy.clip(self.r + value / 360, 0, 1)
        # else:
        self.freq += value / 720

    @override
    def make_value(self) -> PolarPos:
        sign = 1 if self.clockwise else -1
        return PolarPos(
            (
                self.reference_angle
                + sign
                * (
                    (self.pacc.phase * self.arc_length)
                    % (2 * math.pi * self.arc_length)
                )
            )
            % (2 * math.pi),
            self.r,
        )


class RadiusOutEffect(EffectBase):
    """Move outwards along the radius."""

    def __init__(
        self,
        bank: "EffectsBank[PolarPos]",
        name: str,
        freq: float = 0.3,
        r: float = 1.0,
        reference_angle: float = math.pi / 2,
    ) -> None:
        super().__init__(
            bank=bank,
            name=name,
            freq=freq,
            r=r,
            reference_angle=reference_angle,
        )

    @override
    async def phase_speed_change(self, value: int) -> None:
        pass

    @override
    async def phase_speed_change2(self, value: int) -> None:
        # if shift:
        #    self.angle += value / 720
        # else:
        self.freq += value / 720
        if self.freq < 0:
            self.freq = 0

    @override
    def make_value(self) -> PolarPos:
        return PolarPos(
            self.reference_angle,
            self.r * math.sin((self.pacc.phase / 4) % (math.pi / 2)),
        )


class RadiusInEffect(EffectBase):
    """Move inwards along the radius."""

    def __init__(
        self,
        bank: "EffectsBank[PolarPos]",
        name: str,
        freq: float = 0.3,
        r: float = 1.0,
        reference_angle: float = math.pi / 2,
    ) -> None:
        super().__init__(
            bank=bank,
            name=name,
            freq=freq,
            r=r,
            reference_angle=reference_angle,
        )

    @override
    async def phase_speed_change(self, value: int) -> None:
        pass

    @override
    async def phase_speed_change2(self, value: int) -> None:
        # if shift:
        #    self.angle += value / 720
        # else:
        self.freq += value / 720
        if self.freq < 0:
            self.freq = 0

    @override
    def make_value(self) -> PolarPos:
        return PolarPos(
            self.reference_angle,
            self.r * (1 - math.sin((self.pacc.phase / 4) % (math.pi / 2))),
        )


class RadiusBounceEffect(EffectBase):
    """Move back and forth along the radius."""

    def __init__(
        self,
        bank: "EffectsBank[PolarPos]",
        name: str,
        freq: float = 0.3,
        r: float = 1.0,
        reference_angle: float = math.pi / 2,
    ) -> None:
        super().__init__(
            bank=bank,
            name=name,
            freq=freq,
            r=r,
            reference_angle=reference_angle,
        )

    @override
    async def phase_speed_change(self, value: int) -> None:
        pass

    @override
    async def phase_speed_change2(self, value: int) -> None:
        # if shift:
        #    self.angle += value / 720
        # else:
        self.freq += value / 720
        if self.freq < 0:
            self.freq = 0

    @override
    def make_value(self) -> PolarPos:
        return PolarPos(
            self.reference_angle, self.r * (1 + math.sin(self.pacc.phase)) / 2
        )


class PolarEffectsBank(EffectsBank[PolarPos]):
    """Control polar animations."""

    EFFECTS = {
        "circle": CircleEffect,
        "radius in": RadiusInEffect,
        "radius out": RadiusOutEffect,
        "radius bounce": RadiusBounceEffect,
        "arc ⅓ clockwise": partial(ArcEffect, arc_length=1 / 3),
        "arc ⅔ clockwise": partial(ArcEffect, arc_length=2 / 3),
        "arc ⅓ c/clockwise": partial(
            ArcEffect, arc_length=1 / 3, clockwise=False
        ),
        "arc ⅔ c/clockwise": partial(
            ArcEffect, arc_length=2 / 3, clockwise=False
        ),
    }

    def __init__(self, channel: Channel) -> None:
        super().__init__(channel, "polar")
        #: Polar coordinates animator
        self.animator = AlphaBetaAnimator(
            "polar", int(1_000_000_000 / POLAR_FRAME_RATE)
        )

    @override
    async def animation_task(self) -> None:
        async for val in self.animator.values():
            await self.channel.set_polar(val)
