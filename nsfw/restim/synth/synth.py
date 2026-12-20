import logging
from collections.abc import Generator
from typing import override, Unpack, Any

from pyeep.nodes.component import ComponentArgs, PublicComponent

from .effects import Effect, EffectsBank
from .polar import PolarEffectsBank
from .power import PowerEffectsBank
from ..mixer import Mixer, Channel


class EffectSlot:
    def __init__(
        self, synth: "Synth", slot_name: str, bank: str, name: str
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
        # TODO: make this idempotent
        self.effect.start()

    def stop(self) -> None:
        """Stop the effect."""
        self.effect.stop()


class Synth(PublicComponent):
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

    async def set_base_power(self, value: float) -> None:
        """Set the base power."""
        self.channel.base_power = value
        # TODO: trigger sending an updated sample

    async def effect_set(
        self, slot_name: str, bank_name: str, name: str
    ) -> None:
        """Assign an effect to a slot."""
        if (slot := self.effect_slots.get(slot_name)) is None:
            slot = self.init_effect_slot(slot_name, bank_name, name)
        elif not slot.has_effect(bank_name, name):
            slot.set_effect(bank_name, name)

    async def effect_start(self, slot_name: str) -> None:
        """Start an effect slot."""
        if slot := self.effect_slots.get(slot_name):
            slot.start()
        else:
            self.log.error("%r: effect slot not found", slot_name)

    async def effect_stop(self, slot_name: str) -> None:
        """Stop an effect slot."""
        if slot := self.effect_slots.get(slot_name):
            slot.stop()
        else:
            self.log.error("%r: effect slot not found", slot_name)

    async def effect_tempo(self, slot_name: str, value: float) -> None:
        if slot := self.effect_slots.get(slot_name):
            await slot.effect.set_tempo(value)
        else:
            self.log.error("%r: effect slot not found", slot_name)

    async def effect_gain(self, slot_name: str, value: float) -> None:
        if slot := self.effect_slots.get(slot_name):
            await slot.effect.set_gain(value)
        else:
            self.log.error("%r: effect slot not found", slot_name)

    async def effect_reference_angle(
        self, slot_name: str, value: float
    ) -> None:
        if slot := self.effect_slots.get(slot_name):
            await slot.effect.reference_angle_change(value)
        else:
            self.log.error("%r: effect slot not found", slot_name)

    async def phase_hold(self, hold: bool) -> None:
        for effect in self.effects:
            await effect.set_phase_hold(hold)

    async def phase_stop(self) -> None:
        for effect in self.effects:
            await effect.phase_stop()

    async def phase_save(self) -> None:
        for effect in self.effects:
            await effect.phase_save()

    async def phase_restore(self) -> None:
        for effect in self.effects:
            await effect.phase_restore()

    async def phase_speed_change(self, value: int) -> None:
        for effect in self.effects:
            await effect.phase_speed_change(value)

    async def phase_speed_change2(self, value: int) -> None:
        for effect in self.effects:
            await effect.phase_speed_change2(value)

    async def set_carrier_frequency(self, value: float) -> None:
        # Values from 500 to 1000, default 700
        restim_value = 750 + int(round(value * 249))
        self.log.info(
            "Set carrier frequency to %d from %.2f", restim_value, value
        )
        await self.restim.send_tcode_carrier(restim_value)

    async def set_pulse_frequency(self, value: float) -> None:
        # Values from 0 to 100, default 70
        restim_value = 50 + int(round(value * 50))
        self.log.info(
            "Set pulse frequency to %d from %.2f",
            restim_value,
            value,
        )
        await self.restim.send_tcode_pulse_freq(restim_value)

    async def set_pulse_width(self, value: float) -> None:
        # Values from 4 to 10, default 7
        restim_value = 7 + int(round(value * 3))
        self.log.info("Set pulse width to %d from %.2f", restim_value, value)
        await self.restim.send_tcode_pulse_width(restim_value)

    async def set_pulse_random(self, value: float) -> None:
        # Values from 0 to 1, default 0.09
        restim_value = 0.5 + value / 2
        self.log.info("Set pulse random to %.2f from %.2f", restim_value, value)
        await self.restim.send_tcode_pulse_random(restim_value)

    async def set_pulse_rise_time(self, value: float) -> None:
        # Values from 2 to 20, default 2
        restim_value = 11 + int(round(value / 8192 * 9))
        self.log.info("Set pulse rise time to %d from %d", restim_value, value)
        await self.restim.send_tcode_pulse_rise_time(restim_value)
