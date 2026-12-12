import logging
import math
from typing import NamedTuple, override

import numpy

from pyeep.models.animation import Animations, Animation
from pyeep.animator import Animator
from pyeep.midisynth.synth.synth import PhaseAccumulator

from . import events
from .restim import DeckOutput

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
    def __add__[T](self, o: T) -> T:
        # Mixing is currently simulated by keeping the last one.
        # TODO: adding phi and radius could be used to add things like jitter or
        # squeezing to an existing animation
        return o


class AlphaBetaAnimations(Animations[PolarPos]):
    """Mix multiple polar coordinate animations."""

    def __init__(self) -> None:
        super().__init__(zero=PolarPos(0.0, 0.0))


class AlphaBetaAnimator(Animator[PolarPos]):
    """Animation for (alpha, beta) sequences."""

    @override
    def get_animations(self) -> AlphaBetaAnimations:
        return AlphaBetaAnimations()


class CircleAnimation(Animation[PolarPos]):
    """Move along a circle."""

    def __init__(self, freq: float = 0.3, r: float = 1.0) -> None:
        self.pacc = PhaseAccumulator(POLAR_FRAME_RATE)
        #: Frequency in Hz
        self.freq = freq
        #: Circle radius
        self.r = r
        #: Time of the last animation tick, or None at the start
        self.last_time_ns: int | None = None
        #: If True, rotation is paused
        self.hold: bool = False
        #: If True, everything is paused
        self.pause: bool = False

    @property
    def phi(self) -> float:
        return self.pacc.phase

    def set_hold(self, hold: bool) -> None:
        self.hold = hold

    def set_pause(self, pause: bool) -> None:
        self.pause = pause

    def set_phi(self, phi: float) -> None:
        self.pacc.set(phi)

    def set_r(self, r: float) -> None:
        self.r = r

    def jog_dial_command(self, name: str, value: int, shift: bool) -> None:
        match name:
            case "side":
                if shift:
                    self.r = numpy.clip(self.r + value / 360, 0, 1)
                else:
                    self.freq += value / 720
            case "top":
                self.set_phi(self.phi + value / 720 * 2 * math.pi)

    @override
    def value(self, time_ns: int) -> PolarPos | None:
        try:
            if self.last_time_ns is None:
                return PolarPos(self.pacc.phase, self.r)

            if self.hold or self.pause:
                return PolarPos(self.pacc.phase, self.r)

            # Time elapsed since the last call, in nanoseconds
            elapsed = time_ns - self.last_time_ns
            frames = int(round(elapsed * POLAR_FRAME_RATE / 1_000_000_000))
            self.pacc.advance(frames, self.freq)
            return PolarPos(self.pacc.phase, self.r)
        finally:
            self.last_time_ns = time_ns


class PolarAnimations:
    """Control polar animations."""

    def __init__(self, output: DeckOutput, log: logging.Logger) -> None:
        self.log = log
        self.output = output
        #: Saved phi value for cue button
        self.cue_phi: float = 0.0
        self.circle_animation = CircleAnimation()
        #: Polar coordinates animator
        self.circle_animator = AlphaBetaAnimator(
            "pos", int(1_000_000_000 / POLAR_FRAME_RATE)
        )
        self.circle_animator.add_at_next_tick(self.circle_animation)

    async def set_pause(self, on: bool) -> None:
        self.circle_animation.set_pause(on)

    async def animation_task(self) -> None:
        async for val in self.circle_animator.values():
            alpha, beta = val.to_coords()
            await self.output.set_alpha_beta(alpha, beta)

    async def on_event(self, evt: events.DJ) -> bool:
        match evt:
            case events.JogDialTouch():
                self.circle_animation.set_hold(evt.touch)
                if evt.shift:
                    self.circle_animation.freq = 0.0
                return True
            case events.JogDial():
                self.circle_animation.jog_dial_command(
                    evt.name, evt.value, evt.shift
                )
                return True
            case events.DeckButton():
                match evt.name:
                    case "shift cue":
                        if evt.on:
                            self.cue_phi = self.circle_animation.phi
                            self.log.info("angle saved for cue button")
                        return True
                    case "cue":
                        if evt.on:
                            self.circle_animation.set_phi(self.cue_phi)
                            self.log.info("angle restored by cue button")
                        return True
        return False
