import abc
import logging
import math
import asyncio
from typing import override, Protocol, Any, TYPE_CHECKING
from collections import defaultdict

import mido

from pyeep.app.base import AppEvent
from pyeep.midisynth.jack import MIDIInputHandler, MIDIOutputHandler
from pyeep.midisynth.messages import MIDIMessage

from . import events

if TYPE_CHECKING:
    from .stimsynth import StimSynth


class VmeterSource(Protocol):
    """Interface for vmeter information sources."""

    def get_last_volume(self) -> float:
        """Return the last known volume value."""


class FLX4Widget:
    """Handler for a FLX4 button, pot, slider, and so on."""

    def __init__(self, *, flx4: "FLX4") -> None:
        self.flx4 = flx4


class NoteConsumer(FLX4Widget, abc.ABC):
    """Interface for reacting to MIDI note events."""

    @abc.abstractmethod
    def on_note(
        self, channel: int, note: int, on: bool
    ) -> list[AppEvent] | None:
        """Handle a note on/off event."""


class ControlConsumer(FLX4Widget, abc.ABC):
    """Interface for reacting to MIDI control change events."""

    @abc.abstractmethod
    def on_control(
        self, channel: int, control: int, value: int
    ) -> list[AppEvent] | None:
        """Handle a midi control_change event."""


class Value16(ControlConsumer, abc.ABC):
    """Base for controls sending 16bit values."""

    def __init__(self, *, flx4: "FLX4", channel: int, control: int) -> None:
        super().__init__(flx4=flx4)
        self.control = control
        self.hi = 0
        flx4.add_control_consumer(self, channel, control)
        flx4.add_control_consumer(self, channel, control + 32)

    @override
    def on_control(
        self, channel: int, control: int, value: int
    ) -> list[AppEvent] | None:
        if control == self.control:
            self.hi = value
            return []
        elif control == self.control + 32:
            return [self.make_event(self.hi * 128 + value)]
        else:
            return None

    @abc.abstractmethod
    def make_event(self, raw: int) -> events.DJ:
        """Create the event from the full 16bit pot value."""


class Crossfader(Value16):
    """Crossfader, reporting values from -1 (left) to 1 (right)."""

    def __init__(self, *, flx4: "FLX4") -> None:
        super().__init__(flx4=flx4, channel=6, control=31)

    @override
    def make_event(self, raw: int) -> events.DJ:
        value = raw / 16383 * 2 - 1
        return events.Crossfade(value=value)


class DeckWidget(FLX4Widget):
    """Handler for a control on one deck of a FLX4."""

    def __init__(self, *, deck: "Deck", **kwargs: Any) -> None:
        super().__init__(flx4=deck.flx4, **kwargs)
        self.deck = deck


class DeckValue16(DeckWidget, Value16, abc.ABC):
    """Base for deck controls sending 16bit values."""


class EffectsControlWidget(DeckWidget):
    """Handler for a control that targets active effects."""

    def active_keys(self) -> list[str]:
        return [pad.key for pad in self.deck.active_tab.pads if pad.active]


class Tempo(EffectsControlWidget, DeckValue16):
    def __init__(self, *, deck: "Deck") -> None:
        super().__init__(deck=deck, channel=deck.idx, control=0)

    @override
    def make_event(self, raw: int) -> events.DJ:
        value = (8192 - raw) / 8192.0
        return events.EffectsTempo(
            deck=self.deck.name, keys=self.active_keys(), value=value
        )


class Trim(EffectsControlWidget, DeckValue16):
    def __init__(self, deck: "Deck") -> None:
        super().__init__(deck=deck, channel=deck.idx, control=4)

    @override
    def make_event(self, raw: int) -> events.DJ:
        value = raw / 16384.0
        return events.EffectsGain(
            deck=self.deck.name, keys=self.active_keys(), value=value
        )


class Volume(DeckValue16):
    def __init__(self, deck: "Deck") -> None:
        super().__init__(deck=deck, channel=deck.idx, control=19)

    @override
    def make_event(self, raw: int) -> events.DJ:
        value = raw / 16384.0
        return events.Volume(deck=self.deck.name, value=value)


class PitchPot(DeckValue16):
    def __init__(self, deck: "Deck", name: str, control: int) -> None:
        super().__init__(deck=deck, channel=deck.idx, control=control)
        self.name = name

    @override
    def make_event(self, raw: int) -> events.DJ:
        value = (raw - 8192) / 8192.0
        return events.DeckValueRelative(
            deck=self.deck.name, name=self.name, value=value
        )


class CFX(DeckValue16):
    def __init__(self, deck: "Deck") -> None:
        super().__init__(deck=deck, channel=6, control=23 + deck.idx)

    @override
    def make_event(self, raw: int) -> events.DJ:
        value = (raw - 8192) / 8192.0
        return events.DeckValueRelative(
            deck=self.deck.name, name="cfx", value=value
        )


class DeckButton(NoteConsumer):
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
        self.deck.flx4.add_note_consumer(self, channel, note)

    def event(self, on: bool) -> None:
        """Hook to trigger extra action on press/release."""
        pass

    def make_events(self, on: bool) -> list[AppEvent]:
        return [events.DeckButton(deck=self.deck.name, name=self.name, on=on)]

    @override
    def on_note(
        self, channel: int, note: int, on: bool
    ) -> list[AppEvent] | None:
        self.event(on)
        return self.make_events(on)


class ShiftButton(DeckButton):
    @override
    def event(self, on: bool) -> None:
        self.deck.shift = on


class PlayPauseButton(DeckButton):
    def __init__(
        self,
        deck: "Deck",
    ) -> None:
        super().__init__(deck, name="play/pause", channel=deck.idx, note=11)
        self.paused: bool = False
        self.just_paused: bool = False
        # Also react to the shifted button
        self.deck.flx4.add_note_consumer(self, deck.idx, 14)

    @override
    def make_events(self, on: bool) -> list[AppEvent]:
        return [events.Pause(deck=self.deck.name, paused=self.paused)]

    @override
    def on_note(
        self, channel: int, note: int, on: bool
    ) -> list[AppEvent] | None:
        shift = note == 14
        if shift:
            self.paused = not self.paused
            return self.make_events(on)

        if on:
            if not self.paused:
                self.paused = True
                self.just_paused = True
                return self.make_events(on)
        else:
            if self.paused:
                if self.just_paused:
                    self.just_paused = False
                else:
                    self.paused = False
                    return self.make_events(on)

        return []


class CueButton(DeckButton):
    def __init__(self, deck: "Deck") -> None:
        super().__init__(deck, name="cue", channel=deck.idx, note=12)

    @override
    def make_events(self, on: bool) -> list[AppEvent]:
        if on:
            return []
        else:
            return [events.PhaseRestore(deck=self.deck.name)]


class ShiftCueButton(DeckButton):
    def __init__(self, deck: "Deck") -> None:
        super().__init__(deck, name="shift cue", channel=deck.idx, note=72)

    @override
    def make_events(self, on: bool) -> list[AppEvent]:
        if on:
            return [events.PhaseSave(deck=self.deck.name)]
        else:
            return []


class LoadButton(DeckButton):
    def __init__(self, deck: "Deck") -> None:
        super().__init__(
            deck, name="load", channel=6, note=70 if deck.idx == 0 else 71
        )

    @override
    def make_events(self, on: bool) -> list[AppEvent]:
        if on:
            return [
                events.LoadEffect(
                    deck=self.deck.name,
                    effects_bank=self.deck.active_tab.effects_bank,
                )
            ]
        else:
            return []


class ShiftLoadButton(DeckButton):
    def __init__(self, deck: "Deck") -> None:
        super().__init__(
            deck,
            name="shift load",
            channel=6,
            note=104 if deck.idx == 0 else 122,
        )


class Browse(ControlConsumer, NoteConsumer, FLX4Widget):
    """Browse knob/button."""

    def __init__(self, *, flx4: "FLX4") -> None:
        super().__init__(flx4=flx4)
        flx4.add_control_consumer(self, 6, 64)  # Rotate, normal
        flx4.add_control_consumer(self, 6, 100)  # Rotate, shifted
        flx4.add_note_consumer(self, 6, 65)  # Press, normal
        flx4.add_note_consumer(self, 6, 66)  # Press, shifted

    @override
    def on_note(
        self, channel: int, note: int, on: bool
    ) -> list[AppEvent] | None:
        match note:
            case 65:
                return [events.BrowseEnter()]
            case 66:
                return [events.BrowseBack()]
        return None

    @override
    def on_control(
        self, channel: int, control: int, value: int
    ) -> list[AppEvent] | None:
        if value < 64:
            delta = value
        else:
            delta = -(0x7F - value + 1)
        match control:
            case 64:
                if delta < 0:
                    return [events.BrowsePrevious(count=-delta)]
                else:
                    return [events.BrowseNext(count=delta)]
            case 100:
                return []
        return None


class PerformancePadTab(NoteConsumer):
    # MIDI notes by tab number (normal and shifted)
    MIDI_NOTES = (27, 30, 32, 34, 105, 107, 109, 111)
    # Tab names by tab number (normal and shifted)
    TAB_NAMES = (
        "hot cue",
        "pad fx1",
        "beat jump",
        "sampler",
        "keyboard",
        "pad fx2",
        "beat loop",
        "key shift",
    )

    def __init__(
        self,
        deck: "Deck",
        tabidx: int,
        effects_bank: str = "",
    ) -> None:
        self.deck = deck
        #: Name of the effects bank associated with this tab
        self.effects_bank: str = effects_bank
        self.tabidx = tabidx
        self.channel = deck.idx
        self.note = self.MIDI_NOTES[tabidx]
        deck.flx4.add_note_consumer(self, self.channel, self.note)
        self.pads: list["PerformancePad"] = []
        for padidx in range(8):
            pad = PerformancePad(self, padidx)
            self.pads.append(pad)

    def clear_leds(self) -> None:
        # self.deck.flx4.set_led_old(self.deck.idx, self.note, False)
        self.deck.flx4.set_led((0x90, self.note), False)
        for pad in self.pads:
            pad.clear_leds()

    @override
    def on_note(
        self, channel: int, note: int, on: bool
    ) -> list[AppEvent] | None:
        # Only trigger on press
        if not on:
            return []

        # Get the tab number from the note
        if note == self.note:
            tab = self.tabidx + 1
            name = self.TAB_NAMES[self.tabidx]
        else:
            return None

        # Turn on the shift led. The console will turn the previous one off
        self.set_active()

        return [
            events.PerformancePadTabSelected(
                deck=self.deck.name, name=name, tab=tab
            )
        ]

    def set_active(self) -> None:
        """
        Set this tab as active in the console.

        :param tab: tab number (1 to 8)
        """
        # Set the active tab in the deck
        self.deck.active_tab = self

        # Method that works
        self.deck.flx4.set_led((0x90 + self.deck.idx, self.note), True)
        # self.deck.flx4.set_led_old(self.deck.idx, self.note, True)

        # Method that I couldn't make work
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


class PerformancePad(NoteConsumer):
    def __init__(self, tab: PerformancePadTab, padidx: int) -> None:
        self.tab = tab
        #: Identifier used for tracking the corresponding effects
        self.key = f"{tab.tabidx+1}:{padidx+1}"
        self.name = f"performance pad {self.key}"
        self.padidx = padidx
        self.pad = padidx + 1
        self.base_channel = 7 + self.tab.deck.idx * 2
        self.note = self.padidx + self.tab.tabidx * 16
        # True if the unshifted pad is active
        self.active: bool = False
        # True if the shifted pad is also active
        self.selected: bool = False
        tab.deck.flx4.add_note_consumer(self, self.base_channel, self.note)
        tab.deck.flx4.add_note_consumer(self, self.base_channel + 1, self.note)

    def slot_exists(self) -> bool:
        """Check if a slot for this pad exists in the stim synth."""
        return self.key in self.tab.deck.stim_synth.effect_slots

    def toggle_selected(self) -> None:
        if not self.slot_exists():
            return
        if not self.active:
            return
        self.selected = not self.selected

    def toggle_active(self) -> list[AppEvent] | None:
        if self.active:
            # If deactivated: stop animation
            self.active = False
            self.selected = False
            return [events.EffectStop(deck=self.tab.deck.name, key=self.key)]
        elif self.tab.deck.loaded_effect is not None:
            logging.info(
                "%s: activating pad with loaded effect %s.",
                self.key,
                self.tab.deck.loaded_effect,
            )
            # If an effect was just loaded, send EffectSet instead, and
            # consume the loaded effect name
            bank, name = self.tab.deck.loaded_effect
            self.tab.deck.loaded_effect = None
            self.active = True
            self.selected = True
            return [
                events.EffectSet(
                    deck=self.tab.deck.name,
                    key=self.key,
                    bank=bank,
                    name=name,
                )
            ]
        elif self.slot_exists():
            self.active = True
            self.selected = True
            return [events.EffectStart(deck=self.tab.deck.name, key=self.key)]
        else:
            logging.info("%s: pad does not match an active slot", self.key)
            return []

    @override
    def on_note(
        self, channel: int, note: int, on: bool
    ) -> list[AppEvent] | None:
        # React only on button press, ignore release
        if not on:
            return []
        try:
            shift = channel != self.base_channel
            if shift:
                # No event needs to be fired for selection toggle
                self.toggle_selected()
                return []
            else:
                return self.toggle_active()
        finally:
            self.set_led(False, self.active)
            self.set_led(True, self.selected)

    def clear_leds(self) -> None:
        self.set_led(False, False)
        self.set_led(True, False)

    def set_led(self, shift: bool, on: bool) -> None:
        # This also works
        # self.deck.flx4.set_led_old(channel, note, self.active[int(shift)])
        byte0 = 0x97 + int(shift) + self.tab.deck.idx * 2
        self.tab.deck.flx4.set_led((byte0, self.note), on)


class JogDial(EffectsControlWidget, DeckWidget, ControlConsumer, NoteConsumer):
    def __init__(self, deck: "Deck", channel: int) -> None:
        super().__init__(deck=deck)
        self.channel = channel
        #: True if held
        self.held: bool = False
        self.deck.flx4.add_control_consumer(self, self.channel, 33)
        self.deck.flx4.add_control_consumer(self, self.channel, 34)
        self.deck.flx4.add_control_consumer(self, self.channel, 41)
        self.deck.flx4.add_note_consumer(self, self.channel, 54)
        self.deck.flx4.add_note_consumer(self, self.channel, 103)

    @override
    def on_control(
        self, channel: int, control: int, value: int
    ) -> list[AppEvent] | None:
        match control:
            case 33:  # Side rotation
                if self.deck.shift:
                    return [
                        events.EffectsChangeReferenceAngle(
                            deck=self.deck.name,
                            keys=self.active_keys(),
                            value=self.delta(value) / 720 * 2 * math.pi,
                        )
                    ]
                else:
                    return [
                        events.PhaseSpeedChange2(
                            deck=self.deck.name,
                            value=self.delta(value),
                        )
                    ]
            case 34 | 41:  # Top rotation (41=shifted)
                # Shift is currently ignored
                return [
                    events.PhaseSpeedChange(
                        deck=self.deck.name,
                        value=self.delta(value),
                    )
                ]
        return None

    @override
    def on_note(
        self, channel: int, note: int, on: bool
    ) -> list[AppEvent] | None:
        match note:
            case 54:
                self.held = on
                return [events.PhaseHold(deck=self.deck.name, value=on)]
            case 103:
                self.held = on
                if on:
                    return [events.PhaseStop(deck=self.deck.name)]
                else:
                    return []
        return None

    def delta(self, value: int) -> int:
        if value <= 0x3F:
            return 0x3F - value - 1
        elif value >= 0x41:
            return value - 0x41 + 1
        else:
            return 0


class Deck:
    def __init__(
        self, flx4: "FLX4", name: str, idx: int, stim_synth: "StimSynth"
    ) -> None:
        self.flx4 = flx4
        self.name = name
        self.idx = idx
        self.stim_synth = stim_synth
        self.jog_dial = JogDial(self, idx)
        self.shift: bool = False
        #: Set to (bank, name) when an effect has been loaded but not yet
        #: assigned to a pad
        self.loaded_effect: tuple[str, str] | None = None
        self.volume = Volume(self)
        self.pot_hi = PitchPot(self, "hi", 7)
        self.pot_mid = PitchPot(self, "mid", 11)
        self.pot_low = PitchPot(self, "low", 15)
        self.pot_cfx = CFX(self)

        # Initialize performance pads
        self.tabs: list[PerformancePadTab] = [
            PerformancePadTab(self, 0, "polar"),
            PerformancePadTab(self, 1, "power"),
            PerformancePadTab(self, 2, "power"),
            PerformancePadTab(self, 3, "power"),
        ]
        for tabidx in range(4, 8):
            self.tabs.append(PerformancePadTab(self, tabidx))
        self.active_tab: PerformancePadTab = self.tabs[0]

        # Controls that work on the selected pads in the current tab
        self.slider_tempo = Tempo(deck=self)
        self.slider_trim = Trim(deck=self)

        self.btn_shift = ShiftButton(self, "shift", idx, 63)
        self.btn_cue = CueButton(deck=self)
        self.btn_shift_cue = ShiftCueButton(deck=self)
        self.btn_playpause = PlayPauseButton(deck=self)
        self.btn_load = LoadButton(deck=self)
        self.btn_shift_load = ShiftLoadButton(deck=self)

    @override
    def __str__(self) -> str:
        return self.name

    def clear_leds(self) -> None:
        for tab in self.tabs:
            tab.clear_leds()
        self.tabs[0].set_active()
        self.notify_loaded()

    def set_vmeter(self, value: float) -> None:
        """Set the value of the vmeter."""
        self.flx4.set_vmeter(self.idx, value)

    def notify_loaded(self) -> None:
        self.flx4.set_led((0x9F, self.idx), True)


class FLX4(MIDIInputHandler, MIDIOutputHandler):
    """Copy messages from JACK to the main event loop."""

    loop: asyncio.AbstractEventLoop

    def __init__(
        self,
        *,
        name: str = "FLX4",
        queue: asyncio.Queue[AppEvent],
        stim_synths: dict[str, "StimSynth"],
    ) -> None:
        super().__init__(name=name)
        self.queue = queue
        #: Mapping of channel numbers to [control number, consumer]
        self.control_consumers: dict[int, dict[int, ControlConsumer]] = (
            defaultdict(dict)
        )
        #: Mapping of channel numbers to [note number, consumer]
        self.note_consumers: dict[int, dict[int, NoteConsumer]] = defaultdict(
            dict
        )
        self.decks = {
            "left": Deck(self, "left", 0, stim_synth=stim_synths["left"]),
            "right": Deck(self, "right", 1, stim_synth=stim_synths["right"]),
        }
        self.browse = Browse(flx4=self)
        self.crossfader = Crossfader(flx4=self)
        self.at_start: bool = True

    def init(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop

    def add_control_consumer(
        self, consumer: ControlConsumer, channel: int, control: int
    ) -> None:
        self.control_consumers[channel][control] = consumer

    def add_note_consumer(
        self, consumer: NoteConsumer, channel: int, note: int
    ) -> None:
        self.note_consumers[channel][note] = consumer

    def clear_leds(self) -> None:
        for deck in self.decks.values():
            deck.clear_leds()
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
        logging.info("set led old %d %d %d", channel, note, on)
        self.midi_output.port.write_midi_event(0, cmd.bin())

    def set_led(self, led: tuple[int, int], on: bool) -> None:
        """Turn off or on a LED."""
        value = 0x7F if on else 0
        # logging.info("set led %r", [*led, value])
        self.midi_output.port.write_midi_event(0, [*led, value])

    def set_vmeter(self, channel: int, value: float) -> None:
        """Turn off or on a LED."""
        self.midi_output.port.write_midi_event(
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
    def midi_process_input(self, messages: list[MIDIMessage]) -> None:
        # NOTE: this runs in JACK's realtime thread
        unprocessed: list[MIDIMessage] = []
        new_events: list[AppEvent] = []
        for message in messages:
            msg = mido.Message.from_bytes(message.message)
            if (evts := self.process_message(msg)) is not None:
                new_events.extend(evts)
            else:
                unprocessed.append(message)

        if unprocessed:
            frame_time = self.midi_input.jack_client.last_frame_time
            new_events.append(
                events.UnhandledMIDI(
                    frame_time=frame_time, messages=unprocessed
                )
            )

        if new_events:
            asyncio.run_coroutine_threadsafe(
                self.send_app_events(new_events),
                self.loop,
            )

    def update_vmeter(self) -> None:
        for name, deck in self.decks.items():
            last_volume = deck.stim_synth.get_last_volume()
            if last_volume is not None:
                deck.set_vmeter(last_volume)

    @override
    def midi_process_output(self) -> None:
        if self.at_start:
            self.clear_leds()
            self.at_start = False

        self.update_vmeter()
