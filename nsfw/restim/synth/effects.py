import logging
import abc
from typing import override

from pyeep.models.animation import Animation
from pyeep.animator import Animator

from ..mixer import Channel


class StoppableAnimation[T](Animation[T]):
    """Animation that can be stopped and restarted."""

    def __init__(self, *, bank: "EffectsBank[T]", name: str) -> None:
        self.bank = bank
        self.name = name
        self.log = logging.getLogger(f"effect.{self.bank.name}.{self.name}")
        self.stop_requested: bool = False

    def start(self) -> None:
        self.stop_requested = False
        self.bank.animator.add_at_next_tick(self)

    def stop(self) -> None:
        self.stop_requested = True

    @override
    def __str__(self) -> str:
        return self.name


class Effect[T](StoppableAnimation[T], abc.ABC):
    """Animation tied to a performance pad."""

    @abc.abstractmethod
    async def set_pause(self, on: bool) -> None:
        """Set pause state for this effect."""

    @abc.abstractmethod
    async def set_tempo(self, value: float) -> None:
        """Set the tempo for this effect."""

    @abc.abstractmethod
    async def set_gain(self, value: float) -> None:
        """Set the gain for this effect."""

    @abc.abstractmethod
    async def set_phase_hold(self, hold: bool) -> None:
        """Hold/release phase shifts."""

    @abc.abstractmethod
    async def phase_stop(self) -> None:
        """Stop phase shifts."""

    @abc.abstractmethod
    async def phase_save(self) -> None:
        """Save the current phase."""

    @abc.abstractmethod
    async def phase_restore(self) -> None:
        """Restore the last saved phase."""

    @abc.abstractmethod
    async def phase_speed_change(self, value: int) -> None:
        """Change the phase speed."""

    @abc.abstractmethod
    async def phase_speed_change2(self, value: int) -> None:
        """Change the phase speed."""

    @abc.abstractmethod
    async def reference_angle_change(self, value: float) -> None:
        """Change the reference angle."""


class EffectsBank[T](abc.ABC):
    EFFECTS: dict[str, type[Effect[T]]]
    animator: Animator[T]

    def __init__(self, channel: Channel, name: str) -> None:
        self.log = logging.getLogger(f"effects.{channel.name}.{name}")
        self.channel = channel
        self.name = name

    @abc.abstractmethod
    async def animation_task(self) -> None:
        """Task running the actual animations."""

    def create_effect(self, name: str) -> Effect[T] | None:
        """Instantiate a named effect."""
        if (effect_cls := self.EFFECTS.get(name)) is None:
            return None
        return effect_cls(bank=self, name=name)
