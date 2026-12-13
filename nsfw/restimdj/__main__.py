import logging
import argparse
import asyncio
from typing import override, Unpack

from pyeep.app.asynccmd import ApplicationAsyncCmdClientApp
from pyeep.app.base import AppEvent, BaseAppArgs
from pyeep.midisynth.jack import JackClient
from pyeep.midisynth.messages import MIDIMessages

from nsfw.restim.restim import Restim
from .control import RestimControl
from .restim import Mixer
from .flx4 import FLX4, FLX4MIDIInput
from . import events


class Jog(ApplicationAsyncCmdClientApp):
    """DJ Jog console input."""

    def __init__(self, **kwargs: Unpack[BaseAppArgs]) -> None:
        super().__init__(**kwargs)
        self.restim = Restim(name="restim", addr=self.args.ws, hub=self)
        self.mixer = Mixer(self.restim)
        self.restim_control = RestimControl(
            name="restim control", hub=self, mixer=self.mixer
        )
        self.jack = JackClient(self.name, log=self.log)
        self.midi_input = FLX4MIDIInput()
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
            case events.DJ():
                if not await self.restim_control.on_event(evt):
                    self.log.info("unhandled deck event %s", evt)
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
        await self.mixer.start()
        await self.add_component(self.restim_control)

    @override
    async def main_welcome_user(self) -> None:
        await super().main_welcome_user()


if __name__ == "__main__":
    Jog.run()
