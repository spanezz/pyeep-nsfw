import logging
import argparse
import asyncio
import datetime as dt
from collections.abc import Sequence
from typing import override, Unpack, Any

from prompt_toolkit import widgets, layout, formatted_text, filters
from prompt_toolkit.layout import containers

from pyeep.app.asynccmd import ApplicationAsyncCmdClientApp, ApplicationAsyncCmd
from pyeep.app.base import AppEvent, BaseAppArgs
from pyeep.midisynth.jack import JackClient, MIDIInput, MIDIOutput
from pyeep.midisynth.messages import MIDIMessages

from nsfw.restim.restim import Restim
from .stimsynth import StimSynth
from .restim import Mixer
from .flx4 import FLX4
from .effects import EffectsBank
from . import events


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

    def __init__(self, restimdj: "RestimDJ") -> None:
        self.restimdj = restimdj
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

    def _get_text_fragments(self) -> formatted_text.StyleAndTextTuples:
        now = dt.datetime.now(dt.UTC)
        result: formatted_text.StyleAndTextTuples = []

        elapsed = int(
            round((now - self.restimdj.session_start_time).total_seconds())
        )
        result.append(
            (
                "",
                f"Session time: {elapsed // 3600}h {(elapsed // 60) % 60}m"
                f" {elapsed % 60}s\n",
            )
        )
        for deck in self.restimdj.flx4.decks.values():
            result.append(("", f"* {deck.name}\n"))
            synth = self.restimdj.synths[deck.name]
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
    handler_objects: "RestimDJ"

    def __init__(self, handler_object: "RestimDJ") -> None:
        self.status_display = StatusDisplay(handler_object)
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
                self.term_window,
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
                    self.application.invalidate()
            case events.BrowseNext():
                if self.browse_session:
                    for i in range(evt.count):
                        self.browse_session.down()
                    self.application.invalidate()
            case events.BrowseEnter():
                if self.browse_session:
                    await self.browse_session.confirm()
                    self.browse_session = None
            case events.BrowseBack():
                self.browse_session = None


class RestimDJ(ApplicationAsyncCmdClientApp[Interface]):
    """DJ Jog console input."""

    interface_class = Interface

    def __init__(self, **kwargs: Unpack[BaseAppArgs]) -> None:
        super().__init__(**kwargs)
        self.session_start_time = dt.datetime.now(dt.UTC)
        self.restim = Restim(name="restim", addr=self.args.ws, hub=self)
        self.mixer = Mixer(self.restim, channels=2, name="mixer", hub=self)
        self.synths = {
            "left": StimSynth(
                name="left stim synth", deck="left", hub=self, mixer=self.mixer
            ),
            "right": StimSynth(
                name="right stim synth",
                deck="right",
                hub=self,
                mixer=self.mixer,
            ),
        }
        self.jack = JackClient(self.name, log=self.log)
        self.midi_input = MIDIInput(
            "FLX4 inbound",
            connect_all_ports=False,
            process_when_no_messages=True,
        )
        self.midi_output = MIDIOutput("FLX4 LED control")
        # Register outputs before inputs, so that handling inputs can enqueue
        # output MIDI messages after the output has cleared its output port
        # buffer at the start of its jack processing
        self.jack.add_handler(self.midi_output)
        self.jack.add_handler(self.midi_input)
        self.flx4 = FLX4(
            queue=self.main_event_queue,
            stim_synths=self.synths,
        )

    @override
    @classmethod
    def argparser(
        cls, description: str | None = None
    ) -> argparse.ArgumentParser:
        parser = super().argparser(description)
        parser.add_argument(
            "--ws",
            type=str,
            default="ws://localhost:12346/tcode",
            help="Restim t-code websocket URL to connect to",
        )
        return parser

    @override
    async def main_process_event(self, evt: AppEvent) -> None:
        match evt:
            case events.UnhandledMIDI():
                await self.send_event(
                    MIDIMessages(
                        frame_time=evt.frame_time,
                        sample_rate=self.jack.samplerate,
                        messages=evt.messages,
                    )
                )
                for idx, msg in enumerate(evt.messages, start=1):
                    self.log.info(
                        "MIDI event %d/%d: %s", idx, len(evt.messages), msg
                    )
            case events.Browse():
                await self.interface.on_event(evt)
            case events.Crossfade():
                pow_left = (-evt.value + 1) / 2
                pow_right = (evt.value + 1) / 2
                # self.log.info(
                #     "Crossfade left %.2f right %.2f", pow_left, pow_right
                # )
                self.synths["left"].channel.power = pow_left
                self.synths["right"].channel.power = pow_right
            case events.Deck():
                match evt:
                    case events.LoadEffect():
                        # Close an existing session
                        if (
                            old_session := self.interface.browse_session
                        ) is not None:
                            self.interface.browse_session = None

                        if old_session is None or old_session.deck != evt.deck:
                            # TODO: if shift, browse deck setups instead
                            self.interface.browse_session = BrowseEffectBank(
                                self.main_event_queue,
                                deck=evt.deck,
                                bank=self.synths[evt.deck].effect_banks[
                                    evt.effects_bank
                                ],
                            )
                        self.interface.application.invalidate()
                    case _:
                        synth = self.synths[evt.deck]
                        if not await synth.on_event(evt):
                            self.log.info("unhandled deck event %s", evt)
            case BrowseSessionConfirmEvent():
                logging.info(
                    "Browse confirm %s %s",
                    evt.session.deck,
                    evt.session.current_value,
                )
                if isinstance(evt.session, BrowseEffectBank):
                    self.flx4.decks[evt.session.deck].loaded_effect = (
                        evt.session.bank.name,
                        evt.session.current_value,
                    )
            case _:
                await super().main_process_event(evt)

    @override
    async def init(self) -> None:
        self.flx4.init(loop=asyncio.get_running_loop())
        self.midi_input.add_handler(self.flx4)
        INPUT_PORT_NAME = "DDJ-FLX4 MIDI 1 (capture)"
        if not self.midi_input.connect_to(INPUT_PORT_NAME):
            logging.error("MIDI output port %r not found", INPUT_PORT_NAME)

        self.midi_output.add_handler(self.flx4)
        OUTPUT_PORT_NAME = "DDJ-FLX4 MIDI 1 (playback)"
        if not self.midi_output.connect_to(OUTPUT_PORT_NAME):
            logging.error("MIDI command port %r not found", OUTPUT_PORT_NAME)

        await super().init()
        await self.start_task(self.jack.main())
        await self.add_component(self.restim)
        await self.restim.wait_connected()
        await self.add_component(self.mixer)
        await self.add_component(self.synths["left"])
        await self.add_component(self.synths["right"])

    @override
    async def main_welcome_user(self) -> None:
        await super().main_welcome_user()


if __name__ == "__main__":
    RestimDJ.run()
