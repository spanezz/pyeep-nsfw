from typing import override, Unpack

from pyeep.nodes.component import ComponentArgs, PublicComponent

from . import events
from .polar import PolarAnimations
from .power import PowerAnimations
from .restim import Mixer, DeckOutput


class RestimControl(PublicComponent):
    """Get events from a DJ console and use them to control Restim."""

    def __init__(
        self, *, mixer: Mixer, **kwargs: Unpack[ComponentArgs]
    ) -> None:
        super().__init__(**kwargs)
        self.mixer = mixer
        # TODO: remove, and go through mixer for everything
        self.restim = mixer.restim
        self.output = DeckOutput(self.mixer, "left")
        #: Paused state
        self.pause: bool = False
        #: True when we just entered pause, used to avoid resuming from pause
        #: when the play/pause button is depressed
        self.just_paused: bool = False
        #: Polar animations
        self.polar_animations = PolarAnimations(self.output)
        #: Power animations
        self.power_animations = PowerAnimations(self.output)

    def get_last_volume(self) -> float:
        """Return the last volume value to inform vmeters."""
        return self.output.last_volume or 0

    @override
    async def init(self) -> None:
        await super().init()
        await self.polar_animations.init()
        await self.power_animations.init()
        await self.start_task(self.polar_animations.animation_task())
        await self.start_task(self.power_animations.animation_task())

    async def set_pause(self, on: bool) -> None:
        """Set pause state."""
        self.pause = on
        await self.polar_animations.set_pause(on)
        await self.power_animations.set_pause(on)
        self.log.info("Pause state: %s", self.pause)

    async def on_event(self, evt: events.DJ) -> bool:
        if not isinstance(evt, events.Deck):
            return False
        if evt.deck != "left":
            return False
        handled = False
        match evt:
            case events.DeckButton():
                match evt.name:
                    case "play/pause":
                        if evt.on:
                            if not self.pause:
                                await self.set_pause(True)
                                self.just_paused = True
                        else:
                            if self.pause:
                                if self.just_paused:
                                    self.just_paused = False
                                else:
                                    await self.set_pause(False)
                        handled = True
                    case "shift play/pause":
                        await self.set_pause(not self.pause)
                        handled = True
            case events.DeckValue():
                match evt.name:
                    case "cfx":
                        # Values from 500 to 1000, default 700
                        value = 750 + int(round(evt.value * 249))
                        self.log.info(
                            "Set carrier frequency to %d from %.2f",
                            value,
                            evt.value,
                        )
                        await self.restim.send_tcode_carrier(value)
                        handled = True
                    case "hi":
                        # Values from 0 to 100, default 70
                        value = 50 + int(round(evt.value * 50))
                        self.log.info(
                            "Set pulse frequency to %d from %.2f",
                            value,
                            evt.value,
                        )
                        await self.restim.send_tcode_pulse_freq(value)
                        handled = True
                    case "mid":
                        # Values from 4 to 10, default 7
                        value = 7 + int(round(evt.value * 3))
                        self.log.info(
                            "Set pulse width to %d from %.2f",
                            value,
                            evt.value,
                        )
                        await self.restim.send_tcode_pulse_width(value)
                        handled = True
                    case "low":
                        # Values from 0 to 1, default 0.09
                        value = 0.5 + evt.value / 2
                        self.log.info(
                            "Set pulse random to %.2f from %.2f",
                            value,
                            evt.value,
                        )
                        await self.restim.send_tcode_pulse_random(value)
                        handled = True
                    # case "cfx":
                    #     # Values from 2 to 20, default 2
                    #     value = 11 + int(round(evt.value / 8192 * 9))
                    #     self.log.info(
                    #         "Set pulse rise time to %d from %d",
                    #         value,
                    #         evt.value,
                    #     )
                    #     await self.restim.send_tcode_pulse_rise_time(value)

        if not handled:
            handled = await self.polar_animations.on_event(evt) or handled
            handled = await self.power_animations.on_event(evt) or handled

        return handled
