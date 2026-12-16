import logging
import abc
from typing import Any, Callable, Generator, override

from pyeep.models.animation import Animation
from pyeep.animator import Animator

from . import events
from .restim import DeckOutput


class PerformancePadAnimation[T](Animation[T], abc.ABC):
    """Animation tied to a performance pad."""

    CATEGORY: str

    def __init__(self, name: str) -> None:
        self.log = logging.getLogger(f"animations.{self.CATEGORY}.{name}")
        self.name = name
        self.stop_requested: bool = False

    def stop(self) -> None:
        self.stop_requested = True

    @override
    def __str__(self) -> str:
        return self.name

    @abc.abstractmethod
    async def on_event(self, evt: events.Deck) -> bool:
        """Process an event from a console deck."""


class PadAnimations[T](abc.ABC):
    ANIMATION_BANKS: list[list[Callable[[], PerformancePadAnimation[T]] | None]]
    animator: Animator[T]

    def __init__(self, output: DeckOutput, name: str) -> None:
        self.log = logging.getLogger(f"animation.{output.name}.{name}")
        self.output = output
        self.name = name
        #: Active animations, by performance pad tab
        self.active: dict[str, PerformancePadAnimation[T]] = {}
        #: Currently selected animations
        self.selected: set[PerformancePadAnimation[T]] = set()
        #: Pad tabs that we handle
        self.my_tabs: set[int] = set()
        #: True if we receive animation tune events
        self.active_tune_events: bool = False

    async def init(self) -> None:
        self.active_tune_events = 1 in self.my_tabs

    @abc.abstractmethod
    async def set_pause(self, on: bool) -> None:
        """Set pause state for these animations."""

    def active_animations(self) -> Generator[PerformancePadAnimation[T]]:
        """Return the sequence of active animations."""
        yield from self.active.values()

    async def set_animation(
        self,
        key: str,
        animation_cls: Callable[[], PerformancePadAnimation[T]],
        active: bool,
        selected: bool,
    ) -> None:
        """Turn an animation on or off."""
        current = self.active.get(key)

        if current and not active:
            assert isinstance(current, PerformancePadAnimation)
            current.stop()
            del self.active[key]
            self.log.info("Animation %s stopped", current)
        elif active and not current:
            if animation_cls is None:
                self.log.info("No animation for %s", key)
            else:
                current = animation_cls()
                self.animator.add_at_next_tick(current)
                self.active[key] = current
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

    async def on_event(self, evt: events.Deck) -> bool:
        match evt:
            case events.PerformancePadTabSelected():
                self.active_tune_events = evt.tab in self.my_tabs
                return True
            case events.PerformancePad():
                if evt.tab not in self.my_tabs:
                    return False
                animation_bank = self.ANIMATION_BANKS[evt.tab - 1]
                animation_cls = animation_bank[evt.pad - 1]
                if animation_cls is not None:
                    key = f"{evt.tab}:{evt.pad}"
                    await self.set_animation(
                        key, animation_cls, evt.active, evt.selected
                    )
                for animation in self.active_animations():
                    if isinstance(animation, PerformancePadAnimation):
                        if not animation.stop_requested:
                            self.log.info("Active animation: %s", animation)
                return True
            case events.DeckValue():
                match evt.name:
                    case "trim" | "tempo":
                        if self.active_tune_events:
                            return await self.on_animation_event(evt)
                        else:
                            return True
        return False
