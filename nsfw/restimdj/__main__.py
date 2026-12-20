import logging
import argparse
import asyncio
from typing import override, Unpack

from pyeep.app.asynccmd import ApplicationAsyncCmdClientApp
from pyeep.app.base import AppEvent, BaseAppArgs
from pyeep.midisynth.jack import JackClient, MIDIInput, MIDIOutput
from pyeep.midisynth.messages import MIDIMessages

from nsfw.restim.restim import Restim
from nsfw.restim.mixer import Mixer
from nsfw.restim.synth.synth import Synth as StimSynth
from .flx4 import FLX4
from . import events, ui


class RestimDJ(ApplicationAsyncCmdClientApp[ui.Interface]):
    """DJ Jog console input."""

    interface_class = ui.Interface

    def __init__(self, **kwargs: Unpack[BaseAppArgs]) -> None:
        super().__init__(**kwargs)
        self.interface.term.merge_window_size = 3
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
        self.interface.status_display.start_session(self.flx4, self.synths)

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
        if isinstance(evt, events.DJ):
            # self.interface.term.add_event(ui.EventDisplayDJ(evt))
            self.log.info(
                "DJ event: %s",
                evt,
                extra={"tag": evt.merge_tag()},
            )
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
                            self.interface.browse_session = ui.BrowseEffectBank(
                                self.main_event_queue,
                                deck=evt.deck,
                                bank=self.synths[evt.deck].effect_banks[
                                    evt.effects_bank
                                ],
                            )
                        self.interface.application.invalidate()
                    case _:
                        await self.on_deck_event(self.synths[evt.deck], evt)
            case ui.BrowseSessionConfirmEvent():
                logging.info(
                    "Browse confirm %s %s",
                    evt.session.deck,
                    evt.session.current_value,
                )
                if isinstance(evt.session, ui.BrowseEffectBank):
                    self.flx4.decks[evt.session.deck].loaded_effect = (
                        evt.session.bank.name,
                        evt.session.current_value,
                    )
            case _:
                await super().main_process_event(evt)

    async def on_deck_event(self, synth: StimSynth, evt: events.Deck) -> None:
        """Process an event from a FLX4 deck."""
        match evt:
            case events.Pause():
                await synth.set_pause(evt.paused)
            case events.EffectSet():
                await synth.effect_set(evt.key, evt.bank, evt.name)
            case events.EffectStart():
                await synth.effect_start(evt.key)
            case events.EffectStop():
                await synth.effect_stop(evt.key)
            case events.EffectsTempo():
                for key in evt.keys:
                    await synth.effect_tempo(key, evt.value)
            case events.EffectsGain():
                for key in evt.keys:
                    await synth.effect_gain(key, evt.value)
            case events.EffectsChangeReferenceAngle():
                for key in evt.keys:
                    await synth.effect_reference_angle(key, evt.value)
            case events.Volume():
                await synth.set_base_power(evt.value)
            case events.PhaseHold():
                await synth.phase_hold(evt.value)
            case events.PhaseStop():
                await synth.phase_stop()
            case events.PhaseSave():
                await synth.phase_save()
            case events.PhaseRestore():
                await synth.phase_restore()
            case events.PhaseSpeedChange():
                await synth.phase_speed_change(evt.value)
            case events.PhaseSpeedChange2():
                await synth.phase_speed_change2(evt.value)
            case events.DeckValue():
                match evt.name:
                    case "cfx":
                        await synth.set_carrier_frequency(evt.value)
                    case "hi":
                        await synth.set_pulse_frequency(evt.value)
                    case "mid":
                        await synth.set_pulse_width(evt.value)
                    # case "low":
                    #    await synth.set_pulse_random(evt.value)
                    # case "cfx":
                    #    await synth.set_pulse_rise_time(evt.value)
            case _:
                self.log.info("unhandled deck event %s", evt)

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
