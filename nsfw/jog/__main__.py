import abc
import time as tm
import logging
import argparse
import asyncio
from typing import override, Unpack, Protocol
from collections import defaultdict

import jack
import mido

from pyeep.app.asynccmd import ApplicationAsyncCmdClientApp
from pyeep.app.base import AppEvent, BaseAppArgs
from pyeep.midisynth.jack import JackClient, MIDIHandler, MIDIInput
from pyeep.midisynth.messages import MIDIMessage, MIDIMessages

from nsfw.restim.restim import Restim
from nsfw.jog.restim import RestimControl
from nsfw.jog.app_events import (
    AppEventPad,
    AppEventPadValue,
    AppEventPerformancePad,
    AppEventButton,
    AppEventJogDial,
    AppEventJogDialTouch,
)


class AppEventMIDI(AppEvent):
    def __init__(self, *, frame_time: int, messages: list[MIDIMessage]) -> None:
        self.frame_time = frame_time
        self.messages = messages


class NoteConsumer(abc.ABC):
    @abc.abstractmethod
    def on_note(
        self, channel: int, note: int, on: bool
    ) -> list[AppEvent] | None:
        """Handle a note on/off event."""

    @abc.abstractmethod
    def channels(self) -> list[int]:
        """List channels associated to this consumer."""

    @abc.abstractmethod
    def notes(self) -> list[int]:
        """List notes associated to this consumer."""


class ControlConsumer(abc.ABC):
    @abc.abstractmethod
    def on_control(
        self, channel: int, control: int, value: int
    ) -> list[AppEvent] | None:
        """Handle a midi control_change event."""

    @abc.abstractmethod
    def channels(self) -> list[int]:
        """List channels associated to this consumer."""

    @abc.abstractmethod
    def controls(self) -> list[int]:
        """List controls associated to this consumer."""


class Value16(ControlConsumer):
    def __init__(
        self,
        deck: "Deck",
        name: str,
        channel: int,
        control: int,
        ref: int | None = None,
    ) -> None:
        self.deck = deck
        self.name = name
        self.channel = channel
        self.control = control
        self.value = 0
        self.hi = 0
        #: Reference 0 value for negative ranges
        self.ref = ref

    @override
    def on_control(
        self, channel: int, control: int, value: int
    ) -> list[AppEvent] | None:
        if control == self.control:
            self.hi = value
            return []
        elif control == self.control + 32:
            abs_value = self.hi * 128 + value
            if self.ref is None:
                self.value = abs_value
            elif self.ref < 0:
                self.value = -self.ref - abs_value
            else:
                self.value = abs_value - self.ref
            return [
                AppEventPadValue(
                    deck=self.deck.name, name=self.name, value=self.value
                )
            ]
        else:
            return None

    @override
    def channels(self) -> list[int]:
        return [self.channel]

    @override
    def controls(self) -> list[int]:
        return [self.control, self.control + 32]


class Button(NoteConsumer):
    def __init__(
        self,
        deck: "Deck",
        name: str,
        channel: int,
        note: int,
    ) -> None:
        self.deck = deck
        self.name = name
        self.channel = channel
        self.note = note

    @override
    def channels(self) -> list[int]:
        return [self.channel]

    def event(self, on: bool) -> None:
        """Hook to trigger extra action on press/release."""
        pass

    @override
    def on_note(
        self, channel: int, note: int, on: bool
    ) -> list[AppEvent] | None:
        self.event(on)
        return [AppEventButton(deck=self.deck.name, name=self.name, on=on)]

    @override
    def notes(self) -> list[int]:
        return [self.note]


class PerformancePadTab(Button):
    @override
    def event(self, on: bool) -> None:
        self.deck.tab_leds.set_current(self.note)


class ShiftButton(Button):
    @override
    def event(self, on: bool) -> None:
        self.deck.shift = on


class PerformancePad(NoteConsumer):
    def __init__(self, deck: "Deck", number: int, side: int) -> None:
        self.deck = deck
        self.name = f"performance pad {number}"
        self.side = side
        self.number = number
        self.base_channel = 7 + self.side * 2
        self.active = [False, False]

    @override
    def on_note(
        self, channel: int, note: int, on: bool
    ) -> list[AppEvent] | None:
        # React only on button press, ignore release
        if not on:
            return []
        tab = (note - (self.number - 1)) >> 4
        shift = channel != self.base_channel
        self.active[int(shift)] = not self.active[int(shift)]
        # This also works
        # self.deck.flx4.set_led_old(channel, note, self.active[int(shift)])
        byte0 = 0x97 + int(shift) + self.deck.idx * 2
        byte1 = (self.number - 1) + tab * 16
        self.deck.flx4.set_led((byte0, byte1), self.active[int(shift)])
        return [
            AppEventPerformancePad(
                deck=self.deck.name,
                number=self.number,
                tab=tab,
                shift=shift,
                on=self.active[int(shift)],
            )
        ]

    @override
    def channels(self) -> list[int]:
        base = self.base_channel
        return [base, base + 1]

    @override
    def notes(self) -> list[int]:
        base = self.number - 1
        return [
            base,
            base + 16,
            base + 32,
            base + 48,
            base + 64,
            base + 80,
            base + 96,
            base + 112,
        ]


class VmeterSource(Protocol):
    """Interface for vmeter information sources."""

    def get_last_volume(self) -> float:
        """Return the last known volume value."""


class JogDial(ControlConsumer, NoteConsumer):
    def __init__(self, deck: "Deck", channel: int) -> None:
        self.deck = deck
        self.channel = channel
        #: True if held
        self.held: bool = False

    @override
    def on_control(
        self, channel: int, control: int, value: int
    ) -> list[AppEvent] | None:
        match control:
            case 33:
                return [
                    AppEventJogDial(
                        deck=self.deck.name,
                        name="side",
                        value=self.delta(value),
                        shift=self.deck.shift,
                    )
                ]
            case 34 | 41:
                return [
                    AppEventJogDial(
                        deck=self.deck.name,
                        name="top",
                        value=self.delta(value),
                        shift=False,
                    )
                ]
        return None

    @override
    def channels(self) -> list[int]:
        return [self.channel]

    @override
    def controls(self) -> list[int]:
        return [33, 34, 41]

    @override
    def on_note(
        self, channel: int, note: int, on: bool
    ) -> list[AppEvent] | None:
        match note:
            case 54:
                self.held = on
                return [
                    AppEventJogDialTouch(
                        deck=self.deck.name, touch=on, shift=False
                    )
                ]
            case 103:
                self.held = on
                return [
                    AppEventJogDialTouch(
                        deck=self.deck.name, touch=on, shift=True
                    )
                ]
        return None

    @override
    def notes(self) -> list[int]:
        return [54, 103]

    def delta(self, value: int) -> int:
        if value <= 0x3F:
            return 0x3F - value - 1
        elif value >= 0x41:
            return value - 0x41 + 1
        else:
            return 0


class PerformancePadTabLeds:
    """Control performance pad tab LEDs."""

    def __init__(self, flx4: "FLX4", deck: int) -> None:
        self.flx4 = flx4
        self.deck = deck
        self.current = 27

    # Method that works
    def set_current(self, note: int) -> None:
        # self.flx4.set_led_old(self.deck, self.current, False)
        self.flx4.set_led_old(self.deck, note, True)

    def clear(self) -> None:
        self.flx4.set_led_old(self.deck, self.current, True)

    # Method that does not work
    # LEDS_BY_NOTE = {
    #     27: [(0x90, 0x1B), (0x91, 0x1B)],
    #     105: [(0x90, 0x69), (0x91, 0x69)],
    #     30: [(0x90, 0x1E), (0x91, 0x1E)],
    #     107: [(0x90, 0x6B), (0x91, 0x6B)],
    #     32: [(0x90, 0x20), (0x91, 0x20)],
    #     109: [(0x90, 0x6D), (0x91, 0x6D)],
    #     34: [(0x90, 0x22), (0x91, 0x22)],
    #     111: [(0x90, 0x6F), (0x91, 0x6F)],
    # }

    # def set_current(self, note: int) -> None:
    #     old_led = self.LEDS_BY_NOTE[self.current][self.deck]
    #     new_led = self.LEDS_BY_NOTE[note][self.deck]
    #     self.flx4.set_led(old_led, False)
    #     self.flx4.set_led(new_led, False)
    #     self.current = note


class Deck:
    def __init__(self, flx4: "FLX4", name: str, idx: int) -> None:
        self.flx4 = flx4
        self.name = name
        self.idx = idx
        self.jog_dial = JogDial(self, idx)
        self.tab_leds = PerformancePadTabLeds(flx4, idx)
        self.shift: bool = False
        flx4.add_control_consumer(self.jog_dial)
        flx4.add_note_consumer(self.jog_dial)
        flx4.add_control_consumer(Value16(self, "tempo", idx, 0, -8192))
        flx4.add_control_consumer(Value16(self, "volume", idx, 19))
        flx4.add_control_consumer(Value16(self, "trim", idx, 4))
        flx4.add_control_consumer(Value16(self, "hi", idx, 7, 8192))
        flx4.add_control_consumer(Value16(self, "mid", idx, 11, 8192))
        flx4.add_control_consumer(Value16(self, "low", idx, 15, 8192))
        flx4.add_note_consumer(PerformancePadTab(self, "hot cue", idx, 27))
        flx4.add_note_consumer(PerformancePadTab(self, "keyboard", idx, 105))
        flx4.add_note_consumer(PerformancePadTab(self, "pad fx1", idx, 30))
        flx4.add_note_consumer(PerformancePadTab(self, "pad fx2", idx, 107))
        flx4.add_note_consumer(PerformancePadTab(self, "beat jump", idx, 32))
        flx4.add_note_consumer(PerformancePadTab(self, "beat loop", idx, 109))
        flx4.add_note_consumer(PerformancePadTab(self, "sampler", idx, 34))
        flx4.add_note_consumer(PerformancePadTab(self, "key shift", idx, 111))
        flx4.add_note_consumer(ShiftButton(self, "shift", idx, 63))
        flx4.add_note_consumer(Button(self, "cue", idx, 12))
        flx4.add_note_consumer(Button(self, "shift cue", idx, 72))
        flx4.add_note_consumer(Button(self, "play/pause", idx, 11))
        flx4.add_note_consumer(Button(self, "shift play/pause", idx, 14))
        flx4.add_note_consumer(PerformancePad(self, 1, idx))
        flx4.add_note_consumer(PerformancePad(self, 2, idx))
        flx4.add_note_consumer(PerformancePad(self, 3, idx))
        flx4.add_note_consumer(PerformancePad(self, 4, idx))
        flx4.add_note_consumer(PerformancePad(self, 5, idx))
        flx4.add_note_consumer(PerformancePad(self, 6, idx))
        flx4.add_note_consumer(PerformancePad(self, 7, idx))
        flx4.add_note_consumer(PerformancePad(self, 8, idx))
        flx4.add_control_consumer(Value16(self, "cfx", 6, 23 + idx, 8192))

    @override
    def __str__(self) -> str:
        return self.name

    def clear_leds(self) -> None:
        self.tab_leds.clear()
        for pad in range(1, 9):
            for tab in range(4):
                for shift in 0, 1:
                    byte0 = 0x97 + shift + self.idx * 2
                    byte1 = (pad - 1) + tab * 16
                    self.flx4.set_led((byte0, byte1), False)

    def set_vmeter(self, value: float) -> None:
        """Set the value of the vmeter."""
        self.flx4.set_vmeter(self.idx, value)


class FLX4(MIDIHandler):
    """Copy messages from JACK to the main event loop."""

    def __init__(
        self,
        *,
        name: str = "FLX4",
        queue: asyncio.Queue[AppEvent],
        loop: asyncio.AbstractEventLoop,
        vmeter_source: VmeterSource,
    ) -> None:
        super().__init__(name=name)
        self.command_port: jack.OwnMidiPort | None = None
        self.queue = queue
        self.loop = loop
        self.vmeter_source = vmeter_source
        #: Mapping of channel numbers to [control number, consumer]
        self.control_consumers: dict[int, dict[int, ControlConsumer]] = (
            defaultdict(dict)
        )
        #: Mapping of channel numbers to [note number, consumer]
        self.note_consumers: dict[int, dict[int, NoteConsumer]] = defaultdict(
            dict
        )
        self.deck0 = Deck(self, "left", 0)
        self.deck1 = Deck(self, "right", 1)

    @override
    def register(self, midi_input: "MIDIInput") -> None:
        super().register(midi_input)
        PORT_NAME = "DDJ-FLX4 MIDI 1 (playback)"
        command_port = midi_input.jack_client.midi_outports.register(
            "FLX4 commands"
        )
        assert isinstance(command_port, jack.OwnMidiPort)
        self.command_port = command_port
        flx4_input_port: jack.MidiPort | None = None
        for port in midi_input.jack_client.get_ports(
            is_midi=True, is_output=False
        ):
            if port.shortname == PORT_NAME:
                assert isinstance(port, jack.MidiPort)
                flx4_input_port = port
                break
        if flx4_input_port is None:
            logging.error("MIDI command port %r not found", PORT_NAME)
        else:
            midi_input.jack_client.connect(self.command_port, flx4_input_port)

    def add_control_consumer(self, consumer: ControlConsumer) -> None:
        for channel in consumer.channels():
            for control in consumer.controls():
                self.control_consumers[channel][control] = consumer

    def add_note_consumer(self, consumer: NoteConsumer) -> None:
        for channel in consumer.channels():
            for note in consumer.notes():
                self.note_consumers[channel][note] = consumer

    def clear_leds(self) -> None:
        self.deck0.clear_leds()
        self.deck1.clear_leds()
        self.set_vmeter(0, 0)
        self.set_vmeter(1, 0)

    def set_led_old(self, channel: int, note: int, on: bool) -> None:
        """Turn off or on a LED."""
        cmd = mido.Message(
            "note_on",
            channel=channel,
            note=note,
            velocity=0x7F if on else 0,
        )
        assert self.command_port is not None
        self.command_port.write_midi_event(0, cmd.bin())

    def set_led(self, led: tuple[int, int], on: bool) -> None:
        """Turn off or on a LED."""
        value = 0x7F if on else 0
        assert self.command_port is not None
        # logging.info("set led %r", [*led, value])
        self.command_port.write_midi_event(0, [*led, value])

    def set_vmeter(self, channel: int, value: float) -> None:
        """Turn off or on a LED."""
        # This is kept so we can clear the LEDs. Using it to display a vmeter,
        # at the moment, tends to crash LED input
        assert self.command_port is not None
        self.command_port.write_midi_event(
            0, [0xB0 + channel, 0x02, int(value * 127)]
        )

    def process_message(self, msg: mido.Message) -> list[AppEvent] | None:
        """Handle a MIDI message."""
        # NOTE: this runs in JACK's realtime thread
        match msg.type:
            case "note_on" | "note_off":
                note_consumer = self.note_consumers[msg.channel].get(msg.note)
                if note_consumer is not None:
                    return note_consumer.on_note(
                        msg.channel, msg.note, msg.type == "note_on"
                    )

            case "control_change":
                consumer = self.control_consumers[msg.channel].get(msg.control)
                if consumer is not None:
                    return consumer.on_control(
                        msg.channel, msg.control, msg.value
                    )
        return None

    async def send_app_events(self, events: list[AppEvent]) -> None:
        """Send the given events to the queue."""
        for event in events:
            await self.queue.put(event)

    @override
    def midi_process(self, messages: list[MIDIMessage]) -> None:
        # NOTE: this runs in JACK's realtime thread
        unprocessed: list[MIDIMessage] = []
        new_events: list[AppEvent] = []
        for message in messages:
            msg = mido.Message.from_bytes(message.message)
            if (events := self.process_message(msg)) is not None:
                new_events.extend(events)
            else:
                unprocessed.append(message)

        if unprocessed:
            frame_time = self.midi_input.jack_client.last_frame_time
            new_events.append(
                AppEventMIDI(frame_time=frame_time, messages=unprocessed)
            )

        if new_events:
            asyncio.run_coroutine_threadsafe(
                self.send_app_events(new_events),
                self.loop,
            )


class FX4MIDIInput(MIDIInput):
    def __init__(self, *, name: str = "MIDI input") -> None:
        super().__init__(name=name)
        self.vmeter_source: VmeterSource | None = None
        self.flx4: FLX4 | None = None
        self.last_vmeter_time: int | None = None
        self.at_start: bool = True

    def update_vmeter(self) -> None:
        assert self.vmeter_source is not None
        assert self.flx4 is not None

        # Read last sent volume from RestimControl and send it to vmeter
        # TODO: control separate decks separately
        if (last_volume := self.vmeter_source.get_last_volume()) is None:
            return

        MIN_VMETER_INTERVAL_NS = 0.3 * 1_000_000_000

        now = tm.time_ns()
        if self.last_vmeter_time is not None and (
            self.last_vmeter_time + MIN_VMETER_INTERVAL_NS > now
        ):
            return

        self.flx4.deck0.set_vmeter(last_volume)
        self.flx4.deck1.set_vmeter(last_volume)
        self.last_vmeter_time = now

    @override
    def jack_process(self, frames: int) -> None:
        super().jack_process(frames)
        if self.at_start and self.flx4 is not None:
            self.flx4.clear_leds()
            self.at_start = False

        # if self.vmeter_source is not None and self.vmeter_sink is not None:
        #     self.update_vmeter()


class Jog(ApplicationAsyncCmdClientApp):
    """DJ Jog console input."""

    def __init__(self, **kwargs: Unpack[BaseAppArgs]) -> None:
        super().__init__(**kwargs)
        self.restim = Restim(name="restim", addr=self.args.ws, hub=self)
        self.restim_control = RestimControl(
            name="restim control", hub=self, restim=self.restim
        )
        self.jack = JackClient(self.name, log=self.log)
        self.midi_input = FX4MIDIInput()
        self.midi_input.vmeter_source = self.restim_control
        self.jack.add_handler(self.midi_input)

    @override
    @classmethod
    def argparser(
        cls, description: str | None = None
    ) -> argparse.ArgumentParser:
        parser = super().argparser(description)
        parser.add_argument(
            "--ws",
            type=str,
            default="ws://[::1]:12346/tcode",
            help="Restim t-code websocket URL to connect to",
        )
        return parser

    @override
    async def main_process_event(self, evt: AppEvent) -> None:
        match evt:
            case AppEventMIDI():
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
            case AppEventPad():
                await self.restim_control.on_pad_event(evt)
            case _:
                await super().main_process_event(evt)

    @override
    async def init(self) -> None:
        flx4 = FLX4(
            queue=self.main_event_queue,
            loop=asyncio.get_running_loop(),
            vmeter_source=self.restim_control,
        )
        self.midi_input.flx4 = flx4
        self.midi_input.add_handler(flx4)
        await super().init()
        await self.start_task(self.jack.main())
        await self.add_component(self.restim)
        await self.restim.wait_connected()
        await self.add_component(self.restim_control)

    @override
    async def main_welcome_user(self) -> None:
        await super().main_welcome_user()


if __name__ == "__main__":
    Jog.run()
