import abc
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
    AppEventJogDial,
    AppEventJogDialTouch,
)


class AppEventMIDI(AppEvent):
    def __init__(self, *, frame_time: int, messages: list[MIDIMessage]) -> None:
        self.frame_time = frame_time
        self.messages = messages


class ControlConsumer(abc.ABC):
    channel: int

    @abc.abstractmethod
    def on_control(self, control: int, value: int) -> list[AppEvent] | None:
        """Handle a midi control_change event."""

    @abc.abstractmethod
    def controls(self) -> list[int]:
        """List controls associated to this Control."""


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
    def on_control(self, control: int, value: int) -> list[AppEvent] | None:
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
    def controls(self) -> list[int]:
        return [self.control, self.control + 32]


class Pad(ControlConsumer):
    def __init__(self, name: str, channel: int) -> None:
        self.name = name
        self.channel = channel
        #: True if held
        self.held: bool = False

    @override
    def __str__(self) -> str:
        held = "yes" if self.held else "no"
        return f"{self.name} top:{self.top_pos:.1f} side:{self.side_pos:.1f} held:{held} t:{self.tempo.value} v:{self.volume.value} trim:{self.trim.value} hi:{self.hi.value} mid:{self.mid.value} low:{self.low.value}"

    @override
    def on_control(self, control: int, value: int) -> list[AppEvent] | None:
        match control:
            case 33 | 34:
                return self.move(control, value)
        return None

    @override
    def controls(self) -> list[int]:
        return [33, 34]

    def touch(self, on: bool) -> list[AppEvent]:
        self.held = on
        return [AppEventJogDialTouch(pad=self.name, touch=on)]

    def delta(self, value: int) -> int:
        if value <= 0x3F:
            return 0x3F - value - 1
        elif value >= 0x41:
            return value - 0x41 + 1
        else:
            return 0

    def move(self, control: int, value: int) -> list[AppEvent] | None:
        match control:
            case 33:
                return [
                    AppEventJogDial(
                        pad=self.name, name="side", value=self.delta(value)
                    )
                ]
            case 34:
                return [
                    AppEventJogDial(
                        pad=self.name, name="top", value=self.delta(value)
                    )
                ]
            case _:
                return None


class NotifyMIDIEvents(MIDIHandler):
    """Copy messages from JACK to the main event loop."""

    def __init__(
        self,
        *,
        name: str = "NotifyMIDIEvents",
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
        for channel, pad in ((0, "left"), (1, "right")):
            self.add_control_consumer(Value16(pad, "tempo", channel, 0, -8192))
            self.add_control_consumer(Value16(pad, "volume", channel, 19))
            self.add_control_consumer(Value16(pad, "trim", channel, 4))
            self.add_control_consumer(Value16(pad, "hi", channel, 7, 8192))
            self.add_control_consumer(Value16(pad, "mid", channel, 11, 8192))
            self.add_control_consumer(Value16(pad, "low", channel, 15, 8192))
        self.add_control_consumer(Value16("left", "cfx", 6, 23, 8192))
        self.add_control_consumer(Value16("right", "cfx", 6, 24, 8192))
        self.pad0 = Pad("left", 0)
        self.add_control_consumer(self.pad0)
        self.pad1 = Pad("right", 1)
        self.add_control_consumer(self.pad1)

    def add_control_consumer(self, consumer: ControlConsumer) -> None:
        for control in consumer.controls():
            self.control_consumers[consumer.channel][control] = consumer

    def process_message(self, msg: mido.Message) -> list[AppEvent] | None:
        match msg.type:
            case "note_on" | "note_off":
                match msg.note:
                    case 54:
                        match msg.channel:
                            case 0:
                                return self.pad0.touch(msg.type == "note_on")
                            case 1:
                                return self.pad1.touch(msg.type == "note_on")
            case "control_change":
                consumer = self.control_consumers[msg.channel].get(msg.control)
                if consumer is not None:
                    return consumer.on_control(msg.control, msg.value)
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
        notify_midi_events = NotifyMIDIEvents(
            queue=self.main_event_queue, loop=asyncio.get_running_loop()
        )
        self.midi_input.add_handler(notify_midi_events)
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
