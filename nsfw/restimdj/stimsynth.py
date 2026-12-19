import logging
from collections.abc import Generator
from typing import override, Unpack, Any

from pyeep.nodes.component import ComponentArgs, PublicComponent

from . import events
from .effects import Effect, EffectsBank
from .polar import PolarEffectsBank
from .power import PowerEffectsBank
from .restim import Mixer, Channel


class EffectSlot:
    def __init__(
        self, synth: "StimSynth", slot_name: str, bank: str, name: str
    ) -> None:
        self.name = slot_name
        self.log = logging.getLogger(f"{synth.log.name}.effectslot.{slot_name}")
        self.synth = synth
        self.effect = self._create_effect(bank, name)

    def has_effect(self, bank: str, name: str) -> bool:
        """Check if the current effect is the named one."""
        return self.effect.bank.name == bank and self.effect.name == name

    def _create_effect(self, bank: str, name: str) -> Effect[Any]:
        """Instantiate an effect from a bank."""
        if (effects_bank := self.synth.effect_banks.get(bank)) is None:
            raise KeyError(f"effect bank {bank!r} not found")

        if (effect := effects_bank.create_effect(name)) is None:
            raise KeyError(f"effect {name!r} not found in bank {bank!r}")

        return effect

    def set_effect(self, bank: str, name: str) -> None:
        """Change the effect in the slot."""
        self.effect = self._create_effect(bank, name)

    def start(self) -> None:
        """Start the effect."""
        self.effect.start()

    def stop(self) -> None:
        """Stop the effect."""
        self.effect.stop()


class StimSynth(PublicComponent):
    """Get events from a DJ console and use them to control Restim."""

    def __init__(
        self, *, mixer: Mixer, deck: str, **kwargs: Unpack[ComponentArgs]
    ) -> None:
        super().__init__(**kwargs)
        self.deck = deck
        self.mixer = mixer
        self.channel = Channel(
            self.mixer, name=deck, channel=0 if deck == "left" else 1
        )
        # TODO: remove, and go through mixer for everything
        self.restim = mixer.restim
        #: Paused state
        self.pause: bool = False
        self.effect_banks: dict[str, EffectsBank[Any]] = {
            #: Polar animations
            "polar": PolarEffectsBank(self.channel),
            #: Power animations
            "power": PowerEffectsBank(self.channel),
        }
        #: Active effects
        self.effect_slots: dict[str, EffectSlot] = {}

        #: Default effect slot presets at startup
        self.init_effect_slot("1:1", "polar", "circle")
        self.init_effect_slot("1:2", "polar", "radius in")
        self.init_effect_slot("1:3", "polar", "radius out")
        self.init_effect_slot("1:4", "polar", "radius bounce")

        self.init_effect_slot("2:1", "power", "rumble")
        self.init_effect_slot("2:2", "power", "pulse")
        self.init_effect_slot("2:3", "power", "long zap")
        self.init_effect_slot("2:5", "power", "wave")
        self.init_effect_slot("2:6", "power", "climb")

    def init_effect_slot(
        self, slot_name: str, bank: str, name: str
    ) -> EffectSlot:
        """Initialize an effect slot with a default effect."""
        slot = EffectSlot(self, slot_name, bank, name)
        self.effect_slots[slot_name] = slot
        return slot

    def get_last_volume(self) -> float:
        """Return the last volume value to inform vmeters."""
        return self.channel.last_volume or 0

    @override
    async def init(self) -> None:
        await super().init()
        for effects in self.effect_banks.values():
            await self.start_task(effects.animation_task())

    @property
    def effects(self) -> Generator[Effect[Any]]:
        """Iterate all effects."""
        for slot in self.effect_slots.values():
            yield slot.effect

    async def set_pause(self, on: bool) -> None:
        """Set pause state."""
        self.pause = on
        await self.channel.set_pause(on)
        for effect in self.effects:
            await effect.set_pause(on)
        self.log.info("Pause state: %s", self.pause)

    async def on_event(self, evt: events.Deck) -> bool:
        handled = False
        match evt:
            case events.Pause():
                await self.set_pause(evt.paused)
                handled = True
            case events.EffectSet():
                if (slot := self.effect_slots.get(evt.key)) is None:
                    slot = self.init_effect_slot(evt.key, evt.bank, evt.name)
                elif not slot.has_effect(evt.bank, evt.name):
                    slot.set_effect(evt.bank, evt.name)
                slot.start()
                handled = True
            case events.EffectStart():
                if (slot := self.effect_slots.get(evt.key)) is None:
                    self.log.error("%r: effect slot not found", evt.key)
                    return False
                slot.start()
                handled = True
            case events.EffectStop():
                if (slot := self.effect_slots.get(evt.key)) is None:
                    self.log.error("%r: effect slot not found", evt.key)
                    return False
                slot.stop()
                handled = True
            case events.EffectsTempo():
                for key in evt.keys:
                    if slot := self.effect_slots.get(key):
                        await slot.effect.set_tempo(evt.value)
                handled = True
            case events.EffectsGain():
                for key in evt.keys:
                    if slot := self.effect_slots.get(key):
                        await slot.effect.set_gain(evt.value)
                handled = True
            case events.EffectsChangeReferenceAngle():
                for key in evt.keys:
                    if slot := self.effect_slots.get(key):
                        await slot.effect.reference_angle_change(evt.value)
                handled = True
            case events.Volume():
                self.log.info("Set base power %f", evt.value)
                self.channel.base_power = evt.value
                # TODO: trigger sending an updated sample
                handled = True
            case events.PhaseHold():
                for effect in self.effects:
                    await effect.set_phase_hold(evt.value)
                handled = True
            case events.PhaseStop():
                for effect in self.effects:
                    await effect.phase_stop()
                handled = True
            case events.PhaseSave():
                for effect in self.effects:
                    await effect.phase_save()
                handled = True
            case events.PhaseRestore():
                for effect in self.effects:
                    await effect.phase_restore()
                handled = True
            case events.PhaseSpeedChange():
                for effect in self.effects:
                    await effect.phase_speed_change(evt.value)
                handled = True
            case events.PhaseSpeedChange2():
                for effect in self.effects:
                    await effect.phase_speed_change2(evt.value)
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
                    # case "low":
                    #    self.channel.base_power = evt.value
                    #    self.log.info("Set base power to %.2f", evt.value)
                    #    handled = True
                    # case "low":
                    #    # Values from 0 to 1, default 0.09
                    #    value = 0.5 + evt.value / 2
                    #    self.log.info(
                    #        "Set pulse random to %.2f from %.2f",
                    #        value,
                    #        evt.value,
                    #    )
                    #    await self.restim.send_tcode_pulse_random(value)
                    #    handled = True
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
