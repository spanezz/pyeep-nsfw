import abc
import logging
import asyncio
import datetime as dt
from collections.abc import Sequence
from functools import partial
from typing import override, Any, TYPE_CHECKING

import prompt_toolkit
from prompt_toolkit import widgets, layout, formatted_text, filters
from prompt_toolkit.layout import containers
from prompt_toolkit.formatted_text import StyleAndTextTuples

from pyeep.app.asynccmd import ApplicationAsyncCmd, EventDisplayEntry
from pyeep.app.base import AppEvent

from nsfw.restim.synth.effects import EffectsBank
from nsfw.restim.synth.synth import Synth as StimSynth
from . import events

if TYPE_CHECKING:
    from . import flx4


# class EventDisplayDJ(EventDisplayEntry):
#     def __init__(self, event: events.DJ):
#         self.last_event = event
#         self.count = 1
#
#     @override
#     def render(self) -> StyleAndTextTuples:
#         result: StyleAndTextTuples = [
#             ("", "DJ "),
#         ]
#         if self.count > 1:
#             result.append(("", f"[{self.count}] "))
#         result.append(("", str(self.last_event)))
#         return result
#
#     @override
#     def maybe_extend(self, other: "EventDisplayEntry") -> bool:
#         if not isinstance(other, EventDisplayDJ):
#             return False
#         if isinstance(other.last_event, self.last_event.__class__):
#             self.last_event = other.last_event
#             self.count += other.count
#             return True
#         return False


class ColumnContainer(containers.VSplit):
    """
    Same as a VSplit, but it divides horizontal space equally between resizable
    containers.

    Containers with a fixed width are kept as is, so things like VerticalLine
    can be used properly
    """

    @override
    def _divide_widths(self, width: int) -> list[int] | None:
        children = self._all_children
        if not children:
            return []

        fixed_windows: set[containers.Window] = set()
        free_size: int = width
        for child in children:
            if isinstance(child, containers.Window) and isinstance(
                child.width, int
            ):
                free_size -= child.width
                fixed_windows.add(child)

        column_size = free_size // (len(children) - len(fixed_windows))

        result: list[int] = []
        for child in children:
            if child in fixed_windows:
                assert isinstance(child, containers.Window)
                assert isinstance(child.width, int)
                result.append(child.width)
            else:
                result.append(column_size)

        return result


class RowContainer(containers.HSplit):
    """
    Same as a HSplit, but it divides vertical space equally between resizable
    containers.

    Containers with a fixed width are kept as is, so things like HorizontalLine
    can be used properly
    """

    @override
    def _divide_heights(
        self, write_position: layout.screen.WritePosition
    ) -> list[int] | None:
        children = self._all_children
        if not children:
            return []

        fixed_windows: set[containers.Window] = set()
        free_size: int = write_position.height
        for child in children:
            if isinstance(child, containers.Window) and isinstance(
                child.height, int
            ):
                free_size -= child.height
                fixed_windows.add(child)

        row_size = free_size // (len(children) - len(fixed_windows))

        result: list[int] = []
        for child in children:
            if child in fixed_windows:
                assert isinstance(child, containers.Window)
                assert isinstance(child.height, int)
                result.append(child.height)
            else:
                result.append(row_size)

        return result


class BrowseSessionConfirmEvent(AppEvent):
    def __init__(self, session: "BrowseSession") -> None:
        self.session = session


class BrowseSession(widgets.RadioList[str]):
    """UI side of a console load/browse session."""

    def __init__(
        self,
        event_queue: asyncio.Queue[AppEvent],
        items: list[tuple[str, str]],
        *,
        deck: str,
    ) -> None:
        super().__init__(items)
        self.event_queue = event_queue
        self.deck = deck

    def up(self) -> None:
        if self._selected_index == 0:
            self._selected_index = len(self.values) - 1
        else:
            self._selected_index -= 1
        self.current_value = self.values[self._selected_index][0]

    def down(self) -> None:
        logging.info("ItemsSelect down %d", self._selected_index)
        if self._selected_index >= len(self.values) - 1:
            self._selected_index = 0
        else:
            self._selected_index += 1
        self.current_value = self.values[self._selected_index][0]

    async def confirm(self) -> None:
        await self.event_queue.put(BrowseSessionConfirmEvent(self))


class BrowseEffectBank(BrowseSession):
    def __init__(
        self,
        event_queue: asyncio.Queue[AppEvent],
        *,
        deck: str,
        bank: EffectsBank[Any],
    ) -> None:
        items: list[tuple[str, str]] = [
            (name, name) for name in bank.EFFECTS.keys()
        ]
        super().__init__(event_queue, items, deck=deck)
        self.bank = bank


class DisplayWindow(abc.ABC):
    """Readonly display window."""

    container_style: str = ""
    show_scrollbar: bool = True
    dont_extend_height: bool = False

    def __init__(self) -> None:
        # Control and window.
        self.control = layout.controls.FormattedTextControl(
            self.render, focusable=False
        )
        self.window = containers.Window(
            content=self.control,
            style=self.container_style,
            right_margins=[
                layout.margins.ConditionalMargin(
                    margin=layout.margins.ScrollbarMargin(display_arrows=True),
                    filter=filters.Condition(lambda: self.show_scrollbar),
                ),
            ],
            dont_extend_height=self.dont_extend_height,
        )

    @abc.abstractmethod
    def render(self) -> formatted_text.StyleAndTextTuples:
        """Render the contents of the display."""

    def __pt_container__(self) -> containers.Container:
        return self.window


class StatusDisplay(DisplayWindow):
    """Display status on the right bar."""

    def __init__(self) -> None:
        super().__init__()
        self.session_start_time: dt.datetime | None = None
        self.flx4: "flx4.FLX4"
        self.synths: dict[str, "StimSynth"]

    def start_session(
        self, flx4: "flx4.FLX4", synths: dict[str, "StimSynth"]
    ) -> None:
        self.session_start_time = dt.datetime.now(dt.UTC)
        self.flx4 = flx4
        self.synths = synths

    @override
    def render(self) -> formatted_text.StyleAndTextTuples:
        result: formatted_text.StyleAndTextTuples = []

        if self.session_start_time is None:
            return result

        now = dt.datetime.now(dt.UTC)
        elapsed = int(round((now - self.session_start_time).total_seconds()))
        result.append(
            (
                "",
                f"Session time: {elapsed // 3600}h {(elapsed // 60) % 60}m"
                f" {elapsed % 60}s\n",
            )
        )
        for deck in self.flx4.decks.values():
            result.append(("", f"* {deck.name}\n"))
            synth = self.synths[deck.name]
            if (loaded := deck.loaded_effect) is not None:
                result.append(("", f"Loaded {loaded[0]}:{loaded[1]}\n"))
            for slot in synth.effect_slots.values():
                effect = slot.effect
                result.append(
                    (
                        "",
                        f"Slot {slot.name}: {effect.bank.name}:{effect.name}\n",
                    )
                )

        return result


class SynthDeckDisplay(containers.HSplit):
    """Display the status of a synth deck."""

    dont_extend_height = True
    show_scrollbar: bool = False

    def __init__(self, name: str) -> None:
        self.name = name
        self.flx4: "flx4.FLX4"
        self.deck: "flx4.Deck"
        self.synth: "StimSynth"
        super().__init__(
            [
                widgets.Label(self.get_deck_text),
                RowContainer(
                    [
                        ColumnContainer(
                            [
                                widgets.Label(
                                    text=partial(self.get_pad_text, i)
                                )
                                for i in range(4)
                            ]
                        ),
                    ]
                ),
                RowContainer(
                    [
                        ColumnContainer(
                            [
                                widgets.Label(
                                    text=partial(self.get_pad_text, i + 4)
                                )
                                for i in range(4)
                            ]
                        ),
                    ]
                ),
            ]
        )

    def start_session(self, flx4: "flx4.FLX4", synth: "StimSynth") -> None:
        self.flx4 = flx4
        self.deck = flx4.decks[self.name]
        self.synth = synth

    def get_deck_text(self) -> StyleAndTextTuples:
        """Return the label text for the deck status."""
        if not hasattr(self, "synth"):
            return []
        active_tab = self.deck.active_tab
        result: StyleAndTextTuples = []
        result.append(("", f"{active_tab.tabidx+1} {active_tab.name}\n"))
        return result

    def get_pad_text(self, padidx: int) -> StyleAndTextTuples:
        """Return the label text for this pad in the active tab."""
        if not hasattr(self, "synth"):
            return []
        tab = self.deck.active_tab
        pad = tab.pads[padidx]
        slot = self.synth.effect_slots.get(pad.key)
        if slot is not None:
            return [("", f"{slot.effect.name}")]
        else:
            return [("", "-")]


class Interface(ApplicationAsyncCmd):
    def __init__(self, handler_object: object) -> None:
        self.status_display = StatusDisplay()
        self.browse_session: BrowseSession | None = None
        self.deck_left = SynthDeckDisplay("left")
        self.deck_right = SynthDeckDisplay("right")
        super().__init__(handler_object)

    def start_session(
        self, flx4: "flx4.FLX4", synths: dict[str, "StimSynth"]
    ) -> None:
        self.status_display.start_session(flx4, synths)
        self.deck_left.start_session(flx4, synths["left"])
        self.deck_right.start_session(flx4, synths["right"])

    def get_sidebar(self) -> containers.AnyContainer:
        if self.browse_session:
            return self.browse_session
        else:
            return self.status_display

    @override
    def get_main_widgets(self) -> Sequence[containers.AnyContainer]:
        main_area = containers.VSplit(
            [
                self.term,
                widgets.VerticalLine(),
                containers.DynamicContainer(self.get_sidebar),
            ]
        )
        bottom_area = ColumnContainer(
            [self.deck_left, widgets.VerticalLine(), self.deck_right]
        )
        return [
            main_area,
            widgets.HorizontalLine(),
            bottom_area,
            widgets.HorizontalLine(),
            self.cmdline,
        ]

    async def on_event(self, evt: AppEvent) -> None:
        match evt:
            case events.BrowsePrevious():
                if self.browse_session:
                    for i in range(evt.count):
                        self.browse_session.up()
                    self._invalidate()
            case events.BrowseNext():
                if self.browse_session:
                    for i in range(evt.count):
                        self.browse_session.down()
                    self._invalidate()
            case events.BrowseEnter():
                if self.browse_session:
                    await self.browse_session.confirm()
                    self.browse_session = None
            case events.BrowseBack():
                self.browse_session = None

    def _invalidate(self) -> None:
        if app := prompt_toolkit.application.current.get_app_or_none():
            app.invalidate()
