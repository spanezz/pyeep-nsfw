from typing import override, Unpack, Any

from pyeep.nodes.component import ComponentArgs, PublicComponent

from . import events
from .effects import Effect, EffectsBank
from .polar import PolarEffectsBank
from .power import PowerEffectsBank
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
        self.effect_banks: dict[str, EffectsBank[Any]] = {
            #: Polar animations
            "polar": PolarEffectsBank(self.output),
            #: Power animations
            "power": PowerEffectsBank(self.output),
        }
        #: Active effects
        self.effects: dict[str, Effect[Any]] = {}

    def get_last_volume(self) -> float:
        """Return the last volume value to inform vmeters."""
        return self.output.last_volume or 0

    @override
    async def init(self) -> None:
        await super().init()
        for effects in self.effect_banks.values():
            await self.start_task(effects.animation_task())

    async def set_pause(self, on: bool) -> None:
        """Set pause state."""
        self.pause = on
        await self.output.set_pause(on)
        for effect in self.effects.values():
            await effect.set_pause(on)
        self.log.info("Pause state: %s", self.pause)

    async def on_event(self, evt: events.DJ) -> bool:
        if not isinstance(evt, events.Deck):
            return False
        if evt.deck != "left":
            return False
        handled = False
        match evt:
            case events.Pause():
                await self.set_pause(evt.paused)
                handled = True
            case events.EffectStart():
                if (bank := self.effect_banks.get(evt.bank)) is None:
                    self.log.error("%r: effect bank not found", evt.bank)
                    return False
                if (effect := await bank.start_effect(evt.name)) is None:
                    self.log.error(
                        "%r: effect not found in bank %r", evt.name, evt.bank
                    )
                    return False
                self.effects[evt.key] = effect
                handled = True
            case events.EffectStop():
                if (effect := self.effects.get(evt.key)) is None:
                    self.log.error("%r: active effect not found", evt.key)
                    return False
                effect.stop()
                handled = True
            case events.EffectsTempo():
                for key in evt.keys:
                    if effect := self.effects.get(key):
                        await effect.set_tempo(evt.value)
                handled = True
            case events.EffectsGain():
                for key in evt.keys:
                    if effect := self.effects.get(key):
                        await effect.set_gain(evt.value)
                handled = True
            case events.Volume():
                self.log.info("Set volume to %f", evt.value)
                self.output.base_volume = evt.value
                handled = True
            case events.PhaseHold():
                for effect in self.effects.values():
                    await effect.set_phase_hold(evt.value)
                handled = True
            case events.PhaseStop():
                for effect in self.effects.values():
                    await effect.phase_stop()
                handled = True
            case events.PhaseSave():
                for effect in self.effects.values():
                    await effect.phase_save()
                handled = True
            case events.PhaseRestore():
                for effect in self.effects.values():
                    await effect.phase_restore()
                handled = True
            case events.PhaseSpeedChange():
                for effect in self.effects.values():
                    await effect.phase_speed_change(evt.value)
                handled = True
            case events.PhaseSpeedChange2():
                for effect in self.effects.values():
                    await effect.phase_speed_change2(evt.value, evt.shift)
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

        return handled
