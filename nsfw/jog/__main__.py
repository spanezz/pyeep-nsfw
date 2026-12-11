import abc
import logging
import argparse
import asyncio
from typing import override, Unpack
from collections import defaultdict

import mido

from pyeep.app.asynccmd import ApplicationAsyncCmdClientApp
from pyeep.app.base import AppEvent, BaseAppArgs
from pyeep.midisynth.jack import JackClient, MIDIHandler, MIDIInput
from pyeep.midisynth.messages import MIDIMessage, MIDIMessages

from nsfw.restim.restim import Restim
from nsfw.jog.restim import TCodeGenerator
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
        pad: str,
        name: str,
        channel: int,
        control: int,
        ref: int | None = None,
    ) -> None:
        self.pad = pad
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
                AppEventPadValue(pad=self.pad, name=self.name, value=self.value)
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
        pad: str,
        name: str,
        channel: int,
        note: int,
    ) -> None:
        self.pad = pad
        self.name = name
        self.channel = channel
        self.note = note

    @override
    def channels(self) -> list[int]:
        return [self.channel]

    @override
    def on_note(
        self, channel: int, note: int, on: bool
    ) -> list[AppEvent] | None:
        return [AppEventButton(pad=self.pad, name=self.name, on=on)]

    @override
    def notes(self) -> list[int]:
        return [self.note]


class PerformancePad(NoteConsumer):
    def __init__(self, pad: str, number: int, side: int) -> None:
        self.pad = pad
        self.name = f"performance pad {number}"
        self.side = side
        self.number = number

    @override
    def on_note(
        self, channel: int, note: int, on: bool
    ) -> list[AppEvent] | None:
        shift = (note - (self.number - 1)) >> 4
        return [
            AppEventPerformancePad(
                pad=self.pad, number=self.number, shift=shift, on=on
            )
        ]

    @override
    def channels(self) -> list[int]:
        base = 7 + self.side * 2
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


class Pad(ControlConsumer, NoteConsumer):
    def __init__(self, name: str, channel: int) -> None:
        self.name = name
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
                        pad=self.name, name="side", value=self.delta(value)
                    )
                ]
            case 34 | 41:
                return [
                    AppEventJogDial(
                        pad=self.name, name="top", value=self.delta(value)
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
                    AppEventJogDialTouch(pad=self.name, touch=on, shift=False)
                ]
            case 103:
                self.held = on
                return [
                    AppEventJogDialTouch(pad=self.name, touch=on, shift=True)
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


class FLX4(MIDIHandler):
    """Copy messages from JACK to the main event loop."""

    def __init__(
        self,
        *,
        name: str = "FLX4",
        queue: asyncio.Queue[AppEvent],
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        super().__init__(name=name)
        self.queue = queue
        self.loop = loop
        #: Mapping of channel numbers to [control number, consumer]
        self.control_consumers: dict[int, dict[int, ControlConsumer]] = (
            defaultdict(dict)
        )
        #: Mapping of channel numbers to [note number, consumer]
        self.note_consumers: dict[int, dict[int, NoteConsumer]] = defaultdict(
            dict
        )
        for channel, pad in ((0, "left"), (1, "right")):
            self.add_control_consumer(Value16(pad, "tempo", channel, 0, -8192))
            self.add_control_consumer(Value16(pad, "volume", channel, 19))
            self.add_control_consumer(Value16(pad, "trim", channel, 4))
            self.add_control_consumer(Value16(pad, "hi", channel, 7, 8192))
            self.add_control_consumer(Value16(pad, "mid", channel, 11, 8192))
            self.add_control_consumer(Value16(pad, "low", channel, 15, 8192))
            self.add_note_consumer(Button(pad, "hot cue", channel, 27))
            self.add_note_consumer(Button(pad, "keyboard", channel, 105))
            self.add_note_consumer(Button(pad, "pad fx1", channel, 30))
            self.add_note_consumer(Button(pad, "pad fx2", channel, 107))
            self.add_note_consumer(Button(pad, "beat jump", channel, 32))
            self.add_note_consumer(Button(pad, "beat loop", channel, 109))
            self.add_note_consumer(Button(pad, "sampler", channel, 34))
            self.add_note_consumer(Button(pad, "key shift", channel, 111))
            self.add_note_consumer(Button(pad, "shift", channel, 63))
            self.add_note_consumer(Button(pad, "cue", channel, 12))
            self.add_note_consumer(Button(pad, "shift cue", channel, 72))
            self.add_note_consumer(Button(pad, "play/pause", channel, 11))
            self.add_note_consumer(Button(pad, "shift play/pause", channel, 14))
            self.add_note_consumer(PerformancePad(pad, 1, channel))
            self.add_note_consumer(PerformancePad(pad, 2, channel))
            self.add_note_consumer(PerformancePad(pad, 3, channel))
            self.add_note_consumer(PerformancePad(pad, 4, channel))
            self.add_note_consumer(PerformancePad(pad, 5, channel))
            self.add_note_consumer(PerformancePad(pad, 6, channel))
            self.add_note_consumer(PerformancePad(pad, 7, channel))
            self.add_note_consumer(PerformancePad(pad, 8, channel))
        self.add_control_consumer(Value16("left", "cfx", 6, 23, 8192))
        self.add_control_consumer(Value16("right", "cfx", 6, 24, 8192))
        self.pad0 = Pad("left", 0)
        self.add_control_consumer(self.pad0)
        self.add_note_consumer(self.pad0)
        self.pad1 = Pad("right", 1)
        self.add_control_consumer(self.pad1)
        self.add_note_consumer(self.pad1)

    def add_control_consumer(self, consumer: ControlConsumer) -> None:
        for channel in consumer.channels():
            for control in consumer.controls():
                self.control_consumers[channel][control] = consumer

    def add_note_consumer(self, consumer: NoteConsumer) -> None:
        for channel in consumer.channels():
            for note in consumer.notes():
                self.note_consumers[channel][note] = consumer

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


class Jog(ApplicationAsyncCmdClientApp):
    """DJ Jog console input."""

    def __init__(self, **kwargs: Unpack[BaseAppArgs]) -> None:
        super().__init__(**kwargs)
        self.restim = Restim(name="restim", addr=self.args.ws, hub=self)
        self.tcode_generator = TCodeGenerator(
            name="tcode", hub=self, restim=self.restim
        )
        self.jack = JackClient(self.name, log=self.log)
        self.midi_input = MIDIInput()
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
                await self.tcode_generator.on_pad_event(evt)
            case _:
                await super().main_process_event(evt)

    @override
    async def init(self) -> None:
        flx4 = FLX4(
            queue=self.main_event_queue, loop=asyncio.get_running_loop()
        )
        self.midi_input.add_handler(flx4)
        await super().init()
        await self.start_task(self.jack.main())
        await self.add_component(self.restim)
        await self.restim.wait_connected()
        await self.add_component(self.tcode_generator)

    @override
    async def main_welcome_user(self) -> None:
        await super().main_welcome_user()


if __name__ == "__main__":
    Jog.run()
