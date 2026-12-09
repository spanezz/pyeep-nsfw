import abc
import argparse
import asyncio
import logging
from typing import override, Unpack

import mido

from pyeep.app.asynccmd import (
    ApplicationAsyncCmdClientApp,
    PromptSessionClientApp,
)
from pyeep.app.base import AppEvent, BaseAppArgs

from pyeep.midisynth.jack import JackClient, MIDIHandler, MIDIInput
from pyeep.midisynth.messages import MIDIMessage, MIDIMessages


class AppEventMIDI(AppEvent):
    def __init__(self, *, frame_time: int, messages: list[MIDIMessage]) -> None:
        self.frame_time = frame_time
        self.messages = messages


class ControlConsumer(abc.ABC):
    @abc.abstractmethod
    def on_control(self, control: int, value: int) -> bool: ...


class Value16(ControlConsumer):
    def __init__(self, name: str, control: int, ref: int | None = None) -> None:
        self.name = name
        self.control = control
        self.hi = 0
        self.lo = 0
        #: Reference 0 value for negative ranges
        self.ref = ref

    @property
    def value(self) -> int:
        abs_value = self.hi * 256 + self.lo
        if self.ref is None:
            return abs_value
        elif self.ref < 0:
            return -self.ref - abs_value
        else:
            return abs_value - self.ref

    @override
    def on_control(self, control: int, value: int) -> bool:
        if control == self.control:
            self.hi = value
            return True
        elif control == self.control + 32:
            self.lo = value
            return True
        else:
            return False


class Pad:
    def __init__(self, name: str) -> None:
        self.name = name
        #: Top position in degrees
        self.top_pos: float = 0.0
        #: Side position in degrees
        self.side_pos: float = 0.0
        #: True if held
        self.held: bool = False
        #: Mapping of channel numbers to their consumers
        self.channel_consumers: dict[int, ControlConsumer] = {}
        #: Controls
        self.tempo = self.add_value16("tempo", 0, -16384)
        self.volume = self.add_value16("volume", 19)
        self.trim = self.add_value16("trim", 4, 16384)
        self.hi = self.add_value16("hi", 7, 16384)
        self.mid = self.add_value16("mid", 11, 16384)
        self.low = self.add_value16("low", 15, 16384)

    @override
    def __str__(self) -> str:
        held = "yes" if self.held else "no"
        return f"{self.name} top:{self.top_pos:.1f} side:{self.side_pos:.1f} held:{held} t:{self.tempo.value} v:{self.volume.value} trim:{self.trim.value} hi:{self.hi.value} mid:{self.mid.value} low:{self.low.value}"

    def add_value16(
        self, name: str, control: int, ref: int | None = None
    ) -> Value16:
        value16 = Value16(name, control, ref)
        self.channel_consumers[value16.control] = value16
        self.channel_consumers[value16.control + 32] = value16
        return value16

    def on_control_change(self, control: int, value: int) -> bool:
        match control:
            case 33 | 34:
                return self.move(control, value)
            case _:
                if (
                    consumer := self.channel_consumers.get(control)
                ) is not None:
                    return consumer.on_control(control, value)
                else:
                    return False

    def touch(self, on: bool) -> None:
        self.held = on

    def delta(self, value: int) -> float:
        speed = 0.4
        match value:
            case 60 | 61 | 62 | 63:
                return speed * ((value - 63) - 1)
            case 65 | 66 | 67 | 68:
                return speed * (value - 65 + 1)
            case _:
                logging.warning(
                    "Pad %s: unkonwn delta value: %d", self.name, value
                )
                return 0

    def move(self, control: int, value: int) -> bool:
        match control:
            case 33:
                self.side_pos = (self.side_pos + self.delta(value)) % 360
                return True
            case 34:
                self.top_pos = (self.top_pos + self.delta(value)) % 360
                return True
            case _:
                return False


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
        self.pad0 = Pad("left")
        self.pad1 = Pad("right")

    def process_message(self, msg: mido.Message) -> bool:
        match msg.type:
            case "note_on" | "note_off":
                match msg.note:
                    case 54:
                        match msg.channel:
                            case 0:
                                self.pad0.touch(msg.type == "note_on")
                                return True
                            case 1:
                                self.pad1.touch(msg.type == "note_on")
                                return True
            case "control_change":
                match msg.channel:
                    case 0:
                        return self.pad0.on_control_change(
                            msg.control, msg.value
                        )
                    case 1:
                        return self.pad1.on_control_change(
                            msg.control, msg.value
                        )
        return False

    @override
    def midi_process(self, messages: list[MIDIMessage]) -> None:
        # NOTE: this runs in JACK's realtime thread
        unprocessed: list[MIDIMessage] = []
        processed: bool = False
        for message in messages:
            msg = mido.Message.from_bytes(message.message)
            if not self.process_message(msg):
                logging.warning("Unhandled %s", msg.type)
                unprocessed.append(message)
            else:
                processed = True

        if processed:
            logging.info("pad: %s | %s", self.pad0, self.pad1)

        if not unprocessed:
            return

        frame_time = self.midi_input.jack_client.last_frame_time
        asyncio.run_coroutine_threadsafe(
            self.queue.put(
                AppEventMIDI(frame_time=frame_time, messages=unprocessed)
            ),
            self.loop,
        )


class Jog(ApplicationAsyncCmdClientApp):
    """DJ Jog console input."""

    def __init__(self, **kwargs: Unpack[BaseAppArgs]) -> None:
        super().__init__(**kwargs)
        self.jack = JackClient(self.name, log=self.log)
        self.midi_input = MIDIInput()
        self.jack.add_handler(self.midi_input)

    @override
    @classmethod
    def argparser(
        cls, description: str | None = None
    ) -> argparse.ArgumentParser:
        parser = super().argparser(description)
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

    @override
    async def main_welcome_user(self) -> None:
        await super().main_welcome_user()


if __name__ == "__main__":
    Jog.run()
