import abc
import logging
import math
from functools import partial
from typing import NamedTuple, override, Unpack, Self, Any, Callable

import numpy

from pyeep.models.animation import Animations, Animation
from pyeep.nodes.component import ComponentArgs, PublicComponent
from pyeep.animator import Animator, PowerAnimator
from pyeep.midisynth.synth.synth import PhaseAccumulator

from nsfw.restim.restim import Restim
from nsfw.jog.app_events import (
    AppEventPad,
    AppEventPerformancePad,
    AppEventPadValue,
    AppEventJogDial,
    AppEventJogDialTouch,
    AppEventButton,
)

#: Frame rate of polar animation in Hz
POLAR_FRAME_RATE = 20
#: Frame rate of volume animation in Hz
VOLUME_FRAME_RATE = 500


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
        self.freq_scale = 0
        #: Base depth (0 to 1)
        self.depth = 0.1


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
        self.pacc = PhaseAccumulator(VOLUME_FRAME_RATE)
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
            frames = int(round(elapsed * VOLUME_FRAME_RATE / 1_000_000_000))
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
        self.pacc = PhaseAccumulator(VOLUME_FRAME_RATE)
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
            frames = int(round(elapsed * VOLUME_FRAME_RATE / 1_000_000_000))
            freq = self.freq(self.params.freq_scale)
            self.pacc.advance(frames, freq)
            depth = self.params.depth
            return depth * math.sin(self.pacc.phase) / 2
        finally:
            self.last_time_ns = time_ns


PERFORMANCE_PAD_ANIMATION_BANKS: list[
    list[type[PerformancePadAnimation] | None]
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


class EstimModulation:
    """Send parameter change commands to restim."""

    # TODO: also log a trace of them, to be converted to a funscript
    def __init__(self, restim: Restim) -> None:
        self.restim = restim
        self.last_alpha: float | None = None
        self.last_beta: float | None = None
        self.last_volume: float | None = None

    async def set_alpha_beta(self, alpha: float, beta: float) -> None:
        if alpha == self.last_alpha and beta == self.last_beta:
            return
        self.last_alpha = alpha
        self.last_beta = beta
        await self.restim.send_tcode_alpha_beta(alpha, beta)

    async def set_volume(self, volume: float) -> None:
        if volume == self.last_volume:
            return
        self.last_volume = volume
        await self.restim.send_tcode_volume(volume)


class RestimControl(PublicComponent):
    """Get events from a DJ console and use them to control Restim."""

    def __init__(
        self, *, restim: Restim, **kwargs: Unpack[ComponentArgs]
    ) -> None:
        super().__init__(**kwargs)
        self.restim = restim
        self.modulation = EstimModulation(restim)
        self.circle_animation = CircleAnimation()
        #: Base volume
        self.base_volume_animation = BaseVolumeAnimation()
        #: Polar coordinates animator
        self.circle_animator = AlphaBetaAnimator(
            "pos", int(1_000_000_000 / POLAR_FRAME_RATE)
        )
        self.circle_animator.add_at_next_tick(self.circle_animation)
        #: Volume animator
        self.volume_animator = PowerAnimator(
            "volume", int(1_000_000_000 / VOLUME_FRAME_RATE)
        )
        self.volume_animator.add_at_next_tick(self.base_volume_animation)
        self.performance_pad_animation_tunables = (
            PerformancePadAnimationTunables()
        )
        self.performance_pad_animations: list[list[Animation[float] | None]] = [
            [None] * 8,
            [None] * 8,
            [None] * 8,
            [None] * 8,
        ]
        #: Paused state
        self.pause: bool = False
        #: True when we just entered pause, used to avoid resuming from pause
        #: when the play/pause button is depressed
        self.just_paused: bool = False
        #: Saved phi value for cue button
        self.cue_phi: float = 0.0

    def get_last_volume(self) -> float:
        """Return the last volume value to inform vmeters."""
        return self.modulation.last_volume

    @override
    async def init(self) -> None:
        await super().init()
        await self.start_task(self.alpha_beta_task())
        await self.start_task(self.volume_task())

    async def alpha_beta_task(self) -> None:
        async for val in self.circle_animator.values():
            alpha, beta = val.to_coords()
            await self.modulation.set_alpha_beta(alpha, beta)

    async def volume_task(self) -> None:
        async for val in self.volume_animator.values():
            if self.pause:
                await self.modulation.set_volume(0)
            else:
                await self.modulation.set_volume(val)

    async def set_pause(self, on: bool) -> None:
        """Set pause state."""
        self.circle_animation.set_pause(on)
        self.pause = on
        self.log.info("Pause state: %s", self.pause)

    async def on_pad_event(self, evt: AppEventPad) -> None:
        if evt.deck != "left":
            return
        match evt:
            case AppEventJogDialTouch():
                self.circle_animation.set_hold(evt.touch)
                if evt.shift:
                    self.circle_animation.freq = 0.0
            case AppEventJogDial():
                self.circle_animation.jog_dial_command(
                    evt.name, evt.value, evt.shift
                )
            case AppEventPadValue():
                match evt.name:
                    case "volume":
                        value = evt.value / 16383
                        self.log.info("Set volume to %f", value)
                        self.base_volume_animation.set_value(value)
                    case "cfx":
                        # Values from 500 to 1000, default 700
                        value = 750 + int(round(evt.value / 8192 * 249))
                        self.log.info(
                            "Set carrier frequency to %d from %d",
                            value,
                            evt.value,
                        )
                        await self.restim.send_tcode_carrier(value)
                    case "trim":
                        value = evt.value / 16383.0
                        self.performance_pad_animation_tunables.depth = value
                        self.log.info(
                            "Set power modulation depth to %.2f from %d",
                            value,
                            evt.value,
                        )
                    case "tempo":
                        value = evt.value / 8192.0
                        self.performance_pad_animation_tunables.freq_scale = (
                            value
                        )
                        self.log.info(
                            "Set power modulation freqency range to %.2f from %d",
                            value,
                            evt.value,
                        )
                    case "hi":
                        # Values from 0 to 100, default 70
                        value = 50 + int(round(evt.value / 8192 * 50))
                        self.log.info(
                            "Set pulse frequency to %d from %d",
                            value,
                            evt.value,
                        )
                        await self.restim.send_tcode_pulse_freq(value)
                    case "mid":
                        # Values from 4 to 10, default 7
                        value = 7 + int(round(evt.value / 8192 * 3))
                        self.log.info(
                            "Set pulse width to %d from %d",
                            value,
                            evt.value,
                        )
                        await self.restim.send_tcode_pulse_width(value)
                    case "low":
                        # Values from 0 to 1, default 0.09
                        value = 0.5 + (evt.value / 8192) / 2
                        self.log.info(
                            "Set pulse random to %.2f from %d", value, evt.value
                        )
                        await self.restim.send_tcode_pulse_random(value)
                    # case "cfx":
                    #     # Values from 2 to 20, default 2
                    #     value = 11 + int(round(evt.value / 8192 * 9))
                    #     self.log.info(
                    #         "Set pulse rise time to %d from %d",
                    #         value,
                    #         evt.value,
                    #     )
                    #     await self.restim.send_tcode_pulse_rise_time(value)
                    case _:
                        self.log.info("unhandled pad %s", evt)
            case AppEventButton():
                match evt.name:
                    case "play/pause":
                        if evt.on:
                            if not self.pause:
                                await self.set_pause(True)
                                self.just_paused = True
                        else:
                            if self.pause:
                                if self.just_paused:
                                    self.just_paused = False
                                else:
                                    await self.set_pause(False)
                    case "shift play/pause":
                        await self.set_pause(not self.pause)
                    case "shift cue":
                        if evt.on:
                            self.cue_phi = self.circle_animation.phi
                            self.log.info("angle saved for cue button")
                    case "cue":
                        if evt.on:
                            self.circle_animation.set_phi(self.cue_phi)
                            self.log.info("angle restored by cue button")
                    case _:
                        self.log.info("unhandled button %s", evt)
            case AppEventPerformancePad():
                self.log.info("performance pad %s", evt)
                idx = evt.number - 1
                if not evt.shift:
                    if (
                        old := self.performance_pad_animations[evt.tab][idx]
                    ) is not None:
                        old.stop()
                        self.performance_pad_animations[evt.tab][idx] = None
                        self.log.info("Animation %s stopped", old)

                    if evt.on:
                        animation_bank = PERFORMANCE_PAD_ANIMATION_BANKS[
                            evt.tab
                        ]
                        animation_cls = animation_bank[idx]
                        if animation_cls is None:
                            self.log.info("No animation for %s", evt)
                        else:
                            animation = animation_cls(
                                params=self.performance_pad_animation_tunables
                            )
                            self.volume_animator.add_at_next_tick(animation)
                            self.performance_pad_animations[evt.tab][
                                idx
                            ] = animation
                            self.log.info("Animation %s started", animation)
                for _, animation in self.volume_animator.animations.animations:
                    self.log.info("Current animations: %s", animation)
