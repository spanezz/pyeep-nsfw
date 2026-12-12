import abc
import logging
import math
from functools import partial
from typing import NamedTuple, override, Callable

import numpy

from pyeep.models.animation import Animations, Animation
from pyeep.animator import Animator
from pyeep.midisynth.synth.synth import PhaseAccumulator

from . import events
from .restim import DeckOutput
from .animation import PerformancePadAnimation, PadAnimations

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


class AnimationBase(PerformancePadAnimation[PolarPos], abc.ABC):
    """Animation tied to a performance pad."""

    CATEGORY = "polar"

    def __init__(self, name: str, freq: float = 0.3, r: float = 1.0) -> None:
        super().__init__(name)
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

    def set_hold(self, hold: bool) -> None:
        self.hold = hold

    def set_pause(self, pause: bool) -> None:
        self.pause = pause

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
    async def on_event(self, evt: events.Deck) -> bool:
        match evt:
            case events.JogDialTouch():
                self.set_hold(evt.touch)
                if evt.shift:
                    self.freq = 0.0
                return True
            case events.JogDial():
                self.jog_dial_command(evt.name, evt.value, evt.shift)
                return True
            case events.DeckButton():
                match evt.name:
                    case "shift cue":
                        if evt.on:
                            self.cue_phi = self.phi
                            self.log.info("angle saved for cue button")
                        return True
                    case "cue":
                        if evt.on:
                            self.set_phi(self.cue_phi)
                            self.log.info("angle restored by cue button")
                        return True
        return False


class CircleAnimation(AnimationBase):
    """Move along a circle."""

    @override
    def value(self, time_ns: int) -> PolarPos | None:
        if self.stop_requested:
            return None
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


class PolarAnimations(PadAnimations[PolarPos]):
    """Control polar animations."""

    ANIMATION_BANKS = [
        [
            partial(CircleAnimation, name="circle"),
            None,
            None,
            None,
            None,
            None,
            None,
        ],
        [None] * 8,
        [None] * 8,
        [None] * 8,
    ]

    def __init__(self, output: DeckOutput) -> None:
        super().__init__(output, "polar")
        #: Polar coordinates animator
        self.animator = AlphaBetaAnimator(
            "polar", int(1_000_000_000 / POLAR_FRAME_RATE)
        )
        self.my_tabs.add(1)

    @override
    async def set_pause(self, on: bool) -> None:
        for animation in self.active_animations():
            assert isinstance(animation, AnimationBase)
            animation.set_pause(on)

    async def animation_task(self) -> None:
        async for val in self.animator.values():
            alpha, beta = val.to_coords()
            await self.output.set_alpha_beta(alpha, beta)

    @override
    async def on_event(self, evt: events.Deck) -> bool:
        if await super().on_event(evt):
            return True
        return await self.on_animation_event(evt)
