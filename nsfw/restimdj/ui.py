import logging
import asyncio
import datetime as dt
from collections.abc import Sequence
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
    from .flx4 import FLX4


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


class StatusDisplay:
    """Display status on the right bar."""

    container_style: str = ""
    show_scrollbar: bool = True

    def __init__(self) -> None:
        self.session_start_time: dt.datetime | None = None
        self.flx4: "FLX4"
        self.synths: dict[str, "StimSynth"]
        # Control and window.
        self.control = layout.controls.FormattedTextControl(
            self._get_text_fragments, focusable=False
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
            dont_extend_height=False,
        )

    def start_session(
        self, flx4: "FLX4", synths: dict[str, "StimSynth"]
    ) -> None:
        self.session_start_time = dt.datetime.now(dt.UTC)
        self.flx4 = flx4
        self.synths = synths

    def _get_text_fragments(self) -> formatted_text.StyleAndTextTuples:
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

    def __pt_container__(self) -> containers.Container:
        return self.window


class Interface(ApplicationAsyncCmd):
    def __init__(self, handler_object: object) -> None:
        self.status_display = StatusDisplay()
        self.browse_session: BrowseSession | None = None
        super().__init__(handler_object)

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
        return [
            main_area,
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
