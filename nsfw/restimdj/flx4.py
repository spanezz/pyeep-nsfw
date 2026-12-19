import abc
import logging
import math
import time as tm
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
        #: Child widgets
        self.children: list["FLX4Widget"] = []

    def add_widget[T: "FLX4Widget"](self, widget: T) -> T:
        """Add a child widget."""
        self.children.append(widget)
        return widget

    def init(self) -> None:
        """
        Initialize at startup.

        This runs in the JACK process, and can enqueue MIDI commands, for
        example to clear LEDs.
        """
        self.init_self()
        self.init_children()

    def init_self(self) -> None:
        """Initialize this widget."""

    def init_children(self) -> None:
        """Tell child widgets to initialize."""
        for widget in self.children:
            widget.init()

    def app_event(self, event: AppEvent) -> None:
        """Send an event to the app."""
        self.flx4.midi_process_input_app_events.append(event)


class NoteConsumer(FLX4Widget, abc.ABC):
    """Interface for reacting to MIDI note events."""

    @abc.abstractmethod
    def on_note(self, channel: int, note: int, on: bool) -> None:
        """Handle a note on/off event."""


class ControlConsumer(FLX4Widget, abc.ABC):
    """Interface for reacting to MIDI control change events."""

    @abc.abstractmethod
    def on_control(self, channel: int, control: int, value: int) -> None:
        """Handle a midi control_change event."""


class TickConsumer(FLX4Widget, abc.ABC):
    """Interface for reacting at each JACK processing loop."""

    @abc.abstractmethod
    def on_tick(self, ts_ns: int) -> None:
        """Called at every tick, with the current frame timestamp."""


class Value16(ControlConsumer, abc.ABC):
    """Base for controls sending 16bit values."""

    def __init__(self, *, flx4: "FLX4", channel: int, control: int) -> None:
        super().__init__(flx4=flx4)
        self.control = control
        self.hi = 0
        flx4.add_control_consumer(self, channel, control)
        flx4.add_control_consumer(self, channel, control + 32)

    @override
    def on_control(self, channel: int, control: int, value: int) -> None:
        if control == self.control:
            self.hi = value
        elif control == self.control + 32:
            self.on_value(self.hi * 128 + value)

    @abc.abstractmethod
    def on_value(self, raw: int) -> None:
        """A new value has been received."""


class Crossfader(Value16):
    """Crossfader, reporting values from -1 (left) to 1 (right)."""

    def __init__(self, *, flx4: "FLX4") -> None:
        super().__init__(flx4=flx4, channel=6, control=31)

    @override
    def on_value(self, raw: int) -> None:
        value = raw / 16383 * 2 - 1
        self.app_event(events.Crossfade(value=value))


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

    def selected_keys(self) -> list[str]:
        return [pad.key for pad in self.deck.active_tab.pads if pad.selected]


class Tempo(EffectsControlWidget, DeckValue16):
    def __init__(self, *, deck: "Deck") -> None:
        super().__init__(deck=deck, channel=deck.idx, control=0)

    @override
    def on_value(self, raw: int) -> None:
        value = (8192 - raw) / 8192.0
        self.app_event(
            events.EffectsTempo(
                deck=self.deck.name, keys=self.selected_keys(), value=value
            )
        )


class Trim(EffectsControlWidget, DeckValue16, TickConsumer):
    # TRIM cannot be shifted, but we can simulate it.
    #
    # Use a grace period after toggling shifting when we enqueue the change but
    # not send it, to allow to switch the knob between the global and the
    # shifted position
    def __init__(self, deck: "Deck") -> None:
        super().__init__(deck=deck, channel=deck.idx, control=4)
        self.flx4.add_tick_consumer(self)
        # Event held during shift grace period
        self.event_held: events.EffectsGain | None = None

    @override
    def on_tick(self, ts_ns: int) -> None:
        if (
            self.event_held is not None
            and not self.deck.btn_shift.is_grace_period()
        ):
            # If the grace period ended, send the held event
            self.app_event(self.event_held)
            self.event_held = None

    @override
    def on_value(self, raw: int) -> None:
        value = raw / 16384.0
        if self.deck.shift:
            event = events.EffectsGain(
                deck=self.deck.name, keys=self.selected_keys(), value=value
            )
            if self.deck.btn_shift.is_grace_period():
                self.event_held = event
            else:
                self.app_event(event)


class Volume(DeckValue16):
    def __init__(self, deck: "Deck") -> None:
        super().__init__(deck=deck, channel=deck.idx, control=19)

    @override
    def on_value(self, raw: int) -> None:
        value = raw / 16384.0
        self.app_event(events.Volume(deck=self.deck.name, value=value))


class PitchPot(DeckValue16):
    def __init__(self, deck: "Deck", name: str, control: int) -> None:
        super().__init__(deck=deck, channel=deck.idx, control=control)
        self.name = name

    @override
    def on_value(self, raw: int) -> None:
        value = (raw - 8192) / 8192.0
        self.app_event(
            events.DeckValueRelative(
                deck=self.deck.name, name=self.name, value=value
            )
        )


class CFX(DeckValue16):
    def __init__(self, deck: "Deck") -> None:
        super().__init__(deck=deck, channel=6, control=23 + deck.idx)

    @override
    def on_value(self, raw: int) -> None:
        value = (raw - 8192) / 8192.0
        self.app_event(
            events.DeckValueRelative(
                deck=self.deck.name, name="cfx", value=value
            )
        )


class DeckButton(DeckWidget, NoteConsumer):
    def __init__(
        self,
        *,
        deck: "Deck",
        name: str,
        channel: int,
        note: int,
    ) -> None:
        super().__init__(deck=deck)
        self.name = name
        self.channel = channel
        self.note = note
        self.deck.flx4.add_note_consumer(self, channel, note)

    def click(self, on: bool) -> None:
        """Hook to trigger extra action on press/release."""
        self.app_event(
            events.DeckButton(deck=self.deck.name, name=self.name, on=on)
        )

    @override
    def on_note(self, channel: int, note: int, on: bool) -> None:
        self.click(on)


class ShiftButton(DeckButton):
    GRACE_PERIOD_TIME = 500_000_000

    def __init__(self, *, deck: "Deck") -> None:
        super().__init__(deck=deck, name="shift", channel=deck.idx, note=63)
        self.state: bool = False
        #: Timestamp in nanoseconds when shift was last pressed
        self.ts_shift_last_on_ns: int | None = None
        #: Timestamp in nanoseconds when shift was last released
        self.ts_shift_last_off_ns: int | None = None

    def is_long_pressed(self) -> bool:
        if self.ts_shift_last_on_ns is None:
            return False
        elapsed = tm.time_ns() - self.ts_shift_last_on_ns
        return elapsed > self.GRACE_PERIOD_TIME

    def is_long_released(self) -> bool:
        if self.ts_shift_last_off_ns is None:
            return False
        elapsed = tm.time_ns() - self.ts_shift_last_off_ns
        return elapsed > self.GRACE_PERIOD_TIME

    def is_grace_period(self) -> bool:
        """Return True if we are in a grace period after a shift change."""
        if self.ts_shift_last_on_ns is not None and not self.is_long_pressed():
            return True
        if (
            self.ts_shift_last_off_ns is not None
            and not self.is_long_released()
        ):
            return True
        return False

    def update_led(self) -> None:
        if self.state:
            # Unshifted
            self.deck.flx4.set_led(
                (0x90 + self.deck.idx, 0x54), not self.is_grace_period()
            )
            # Shifted
            self.deck.flx4.set_led(
                (0x90 + self.deck.idx, 0x68), not self.is_grace_period()
            )
        else:
            # Unshifted
            self.deck.flx4.set_led(
                (0x90 + self.deck.idx, 0x54), self.is_grace_period()
            )
            # Shifted
            self.deck.flx4.set_led(
                (0x90 + self.deck.idx, 0x68), self.is_grace_period()
            )
        # logging.info("update led %r", self.deck.shift)
        # self.deck.flx4.set_led((0x90, 0x4C), self.deck.shift)
        # self.deck.flx4.set_led((0x90, 0x4C), self.deck.shift)
        # self.deck.flx4.set_led((0x90, 0x58), self.deck.shift)
        # self.deck.flx4.set_led((0x96, 0x00), self.deck.shift)
        # self.deck.flx4.set_led_old(1, 88, self.deck.shift)
        # self.deck.flx4.set_led_old(0, 16, True)
        # self.deck.flx4.set_led((0x90 + self.deck.idx, 0x10), True)
        # self.deck.flx4.set_led((0x90 + self.deck.idx, 0x4C), True)

        # led_on = False

        # if self.ts_shift_last_on_ns is not None and self.is_long_pressed():
        #    led_on = True
        # elif (
        #    self.ts_shift_last_off_ns is not None
        #    and not self.is_long_released()
        # ):
        #    led_on = True

        # self.deck.flx4.set_led((0x90, 0x10), led_on)
        pass

    @override
    def click(self, on: bool) -> None:
        super().click(on)
        self.state = on
        if on:
            self.ts_shift_last_on_ns = tm.time_ns()
            self.ts_shift_last_off_ns = None
        else:
            self.ts_shift_last_on_ns = None
            self.ts_shift_last_off_ns = tm.time_ns()


class PlayPauseButton(DeckButton):
    def __init__(
        self,
        deck: "Deck",
    ) -> None:
        super().__init__(
            deck=deck, name="play/pause", channel=deck.idx, note=11
        )
        self.paused: bool = False
        self.just_paused: bool = False
        # Also react to the shifted button
        self.deck.flx4.add_note_consumer(self, deck.idx, 14)

    def send_state(self, on: bool) -> None:
        self.app_event(events.Pause(deck=self.deck.name, paused=self.paused))

    @override
    def on_note(self, channel: int, note: int, on: bool) -> None:
        shift = note == 14
        if shift:
            self.paused = not self.paused
            self.send_state(on)
            return

        if on:
            if not self.paused:
                self.paused = True
                self.just_paused = True
                self.send_state(on)
                return
        else:
            if self.paused:
                if self.just_paused:
                    self.just_paused = False
                else:
                    self.paused = False
                    self.send_state(on)


class CueButton(DeckButton):
    def __init__(self, deck: "Deck") -> None:
        super().__init__(deck=deck, name="cue", channel=deck.idx, note=12)

    @override
    def click(self, on: bool) -> None:
        if not on:
            self.app_event(events.PhaseRestore(deck=self.deck.name))


class ShiftCueButton(DeckButton):
    def __init__(self, deck: "Deck") -> None:
        super().__init__(deck=deck, name="shift cue", channel=deck.idx, note=72)

    @override
    def click(self, on: bool) -> None:
        if on:
            self.app_event(events.PhaseSave(deck=self.deck.name))


class INButton(DeckButton):
    def __init__(self, deck: "Deck") -> None:
        super().__init__(deck=deck, name="IN", channel=deck.idx, note=16)


# Sample blinking button
# class INButton(DeckButton, TickConsumer):
#     def __init__(self, deck: "Deck") -> None:
#         super().__init__(deck=deck, name="IN", channel=deck.idx, note=16)
#         self.flx4.add_tick_consumer(self)
#
#     @override
#     def on_tick(self, ts_ns: float) -> None:
#         on = (ts_ns // 500_000_000) % 2 == 0
#         self.deck.flx4.set_led((0x90 + self.deck.idx, 0x10), on)


class LoadButton(DeckButton):
    def __init__(self, deck: "Deck") -> None:
        super().__init__(
            deck=deck, name="load", channel=6, note=70 if deck.idx == 0 else 71
        )

    @override
    def click(self, on: bool) -> None:
        if on:
            self.app_event(
                events.LoadEffect(
                    deck=self.deck.name,
                    effects_bank=self.deck.active_tab.effects_bank,
                )
            )


class ShiftLoadButton(DeckButton):
    def __init__(self, deck: "Deck") -> None:
        super().__init__(
            deck=deck,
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
    def on_note(self, channel: int, note: int, on: bool) -> None:
        match note:
            case 65:
                self.app_event(events.BrowseEnter())
            case 66:
                self.app_event(events.BrowseBack())

    @override
    def on_control(self, channel: int, control: int, value: int) -> None:
        if value < 64:
            delta = value
        else:
            delta = -(0x7F - value + 1)
        match control:
            case 64:
                if delta < 0:
                    self.app_event(events.BrowsePrevious(count=-delta))
                else:
                    self.app_event(events.BrowseNext(count=delta))
            case 100:
                # Shift+rotate
                pass


class PerformancePadTab(DeckWidget, NoteConsumer):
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
        super().__init__(deck=deck)
        #: Name of the effects bank associated with this tab
        self.effects_bank: str = effects_bank
        self.tabidx = tabidx
        self.channel = deck.idx
        self.note = self.MIDI_NOTES[tabidx]
        deck.flx4.add_note_consumer(self, self.channel, self.note)
        self.pads: list["PerformancePad"] = []
        for padidx in range(8):
            pad = PerformancePad(self, padidx)
            self.add_widget(pad)
            self.pads.append(pad)

    @override
    def init_self(self) -> None:
        # self.deck.flx4.set_led_old(self.deck.idx, self.note, False)
        if self.tabidx == 0:
            self.deck.flx4.set_led((0x90 + self.deck.idx, self.note), True)

    @override
    def on_note(self, channel: int, note: int, on: bool) -> None:
        # Only trigger on press
        if not on:
            return

        # Get the tab number from the note
        if note == self.note:
            tab = self.tabidx + 1
            name = self.TAB_NAMES[self.tabidx]
        else:
            return

        # Turn on the shift led. The console will turn the previous one off
        self.set_active()

        self.app_event(
            events.PerformancePadTabSelected(
                deck=self.deck.name, name=name, tab=tab
            )
        )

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


class PerformancePad(DeckWidget, NoteConsumer):
    def __init__(self, tab: PerformancePadTab, padidx: int) -> None:
        super().__init__(deck=tab.deck)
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

    @override
    def init_self(self) -> None:
        self.set_led(False, False)
        self.set_led(True, False)

    def slot_exists(self) -> bool:
        """Check if a slot for this pad exists in the stim synth."""
        return self.key in self.tab.deck.stim_synth.effect_slots

    def toggle_selected(self) -> None:
        if not self.slot_exists():
            return
        if not self.active:
            return
        self.selected = not self.selected

    def toggle_active(self) -> None:
        if self.active:
            # If deactivated: stop animation
            self.active = False
            self.selected = False
            self.app_event(
                events.EffectStop(deck=self.tab.deck.name, key=self.key)
            )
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
            self.app_event(
                events.EffectSet(
                    deck=self.tab.deck.name,
                    key=self.key,
                    bank=bank,
                    name=name,
                )
            )
        elif self.slot_exists():
            self.active = True
            self.selected = True
            self.app_event(
                events.EffectStart(deck=self.tab.deck.name, key=self.key)
            )
        else:
            logging.info("%s: pad does not match an active slot", self.key)

    @override
    def on_note(self, channel: int, note: int, on: bool) -> None:
        # React only on button press, ignore release
        if not on:
            return
        try:
            shift = channel != self.base_channel
            if shift:
                # No event needs to be fired for selection toggle
                self.toggle_selected()
            else:
                self.toggle_active()
        finally:
            self.set_led(False, self.active)
            self.set_led(True, self.selected)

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
    def on_control(self, channel: int, control: int, value: int) -> None:
        match control:
            case 33:  # Side rotation
                if self.deck.shift:
                    self.app_event(
                        events.EffectsChangeReferenceAngle(
                            deck=self.deck.name,
                            keys=self.selected_keys(),
                            value=self.delta(value) / 720 * 2 * math.pi,
                        )
                    )
                else:
                    self.app_event(
                        events.PhaseSpeedChange2(
                            deck=self.deck.name,
                            value=self.delta(value),
                        )
                    )
            case 34 | 41:  # Top rotation (41=shifted)
                # Shift is currently ignored
                self.app_event(
                    events.PhaseSpeedChange(
                        deck=self.deck.name,
                        value=self.delta(value),
                    )
                )

    @override
    def on_note(self, channel: int, note: int, on: bool) -> None:
        match note:
            case 54:
                self.held = on
                self.app_event(events.PhaseHold(deck=self.deck.name, value=on))
            case 103:
                self.held = on
                if on:
                    self.app_event(events.PhaseStop(deck=self.deck.name))
        return None

    def delta(self, value: int) -> int:
        if value <= 0x3F:
            return 0x3F - value - 1
        elif value >= 0x41:
            return value - 0x41 + 1
        else:
            return 0


class Deck(FLX4Widget):
    def __init__(
        self, flx4: "FLX4", name: str, idx: int, stim_synth: "StimSynth"
    ) -> None:
        super().__init__(flx4=flx4)
        self.flx4 = flx4
        self.name = name
        self.idx = idx
        self.stim_synth = stim_synth

        self.btn_shift = self.add_widget(ShiftButton(deck=self))

        self.jog_dial = self.add_widget(JogDial(self, idx))
        #: Set to (bank, name) when an effect has been loaded but not yet
        #: assigned to a pad
        self.loaded_effect: tuple[str, str] | None = None

        self.volume = self.add_widget(Volume(self))
        self.pot_hi = self.add_widget(PitchPot(self, "hi", 7))
        self.pot_mid = self.add_widget(PitchPot(self, "mid", 11))
        self.pot_low = self.add_widget(PitchPot(self, "low", 15))
        self.pot_cfx = self.add_widget(CFX(self))

        # Initialize performance pads
        self.tabs: list[PerformancePadTab] = [
            self.add_widget(PerformancePadTab(self, 0, "polar")),
            self.add_widget(PerformancePadTab(self, 1, "power")),
            self.add_widget(PerformancePadTab(self, 2, "power")),
            self.add_widget(PerformancePadTab(self, 3, "power")),
        ]
        for tabidx in range(4, 8):
            self.tabs.append(self.add_widget(PerformancePadTab(self, tabidx)))
        self.active_tab: PerformancePadTab = self.tabs[0]

        # Controls that work on the selected pads in the current tab
        self.slider_tempo = self.add_widget(Tempo(deck=self))
        self.slider_trim = self.add_widget(Trim(deck=self))

        self.btn_cue = self.add_widget(CueButton(deck=self))
        self.btn_shift_cue = self.add_widget(ShiftCueButton(deck=self))
        self.btn_playpause = self.add_widget(PlayPauseButton(deck=self))
        self.btn_load = self.add_widget(LoadButton(deck=self))
        self.btn_shift_load = self.add_widget(ShiftLoadButton(deck=self))
        self.btn_in = self.add_widget(INButton(deck=self))

    @override
    def __str__(self) -> str:
        return self.name

    @override
    def init(self) -> None:
        super().init()
        self.notify_loaded()

    @override
    def init_self(self) -> None:
        super().init_self()
        self.set_vmeter(0)

    @property
    def shift(self) -> bool:
        return self.btn_shift.state

    def set_vmeter(self, value: float) -> None:
        """Set the value of the vmeter."""
        self.flx4.midi_output.port.write_midi_event(
            0, [0xB0 + self.idx, 0x02, int(value * 127)]
        )

    def notify_loaded(self) -> None:
        self.flx4.set_led((0x9F, self.idx), True)

    def update_leds(self) -> None:
        # Update vu-meter
        # TODO: take the values before crossfading, to see what a channel is
        # doing before switching to it
        last_volume = self.stim_synth.get_last_volume()
        if last_volume is not None:
            self.set_vmeter(last_volume)

        # Update shift states
        self.btn_shift.update_led()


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
        #: Application event queue
        self.app_queue = queue

        #: Mapping of channel numbers to [control number, consumer]
        self.control_consumers: dict[int, dict[int, ControlConsumer]] = (
            defaultdict(dict)
        )
        #: Mapping of channel numbers to [note number, consumer]
        self.note_consumers: dict[int, dict[int, NoteConsumer]] = defaultdict(
            dict
        )
        #: List of consumer to call at each processing run
        self.tick_consumers: set[TickConsumer] = set()

        self.decks = {
            "left": Deck(self, "left", 0, stim_synth=stim_synths["left"]),
            "right": Deck(self, "right", 1, stim_synth=stim_synths["right"]),
        }
        self.browse = Browse(flx4=self)
        self.crossfader = Crossfader(flx4=self)
        self.at_start: bool = True
        # Application events enqueued during midi_process_input
        self.midi_process_input_app_events: list[AppEvent] = []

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

    def add_tick_consumer(self, consumer: TickConsumer) -> None:
        self.tick_consumers.add(consumer)

    def set_led_old(self, channel: int, note: int, on: bool) -> None:
        """Turn off or on a LED."""
        cmd = mido.Message(
            "note_on",
            channel=channel,
            note=note,
            velocity=0x7F if on else 0,
        )
        self.midi_output.port.write_midi_event(0, cmd.bin())

    def set_led(self, led: tuple[int, int], on: bool) -> None:
        """Turn off or on a LED."""
        value = 0x7F if on else 0
        # logging.info("set led %r", [*led, value])
        self.midi_output.port.write_midi_event(0, [*led, value])

    def process_message(self, msg: mido.Message) -> bool:
        """Handle a MIDI message."""
        # NOTE: this runs in JACK's realtime thread
        match msg.type:
            case "note_on" | "note_off":
                note_consumer = self.note_consumers[msg.channel].get(msg.note)
                if note_consumer is not None:
                    note_consumer.on_note(
                        msg.channel, msg.note, msg.type == "note_on"
                    )
                    return True
            case "control_change":
                consumer = self.control_consumers[msg.channel].get(msg.control)
                if consumer is not None:
                    consumer.on_control(msg.channel, msg.control, msg.value)
                    return True
        return False

    async def send_app_events(self, events: list[AppEvent]) -> None:
        """Send the given events to the queue."""
        for event in events:
            await self.app_queue.put(event)

    @override
    def midi_process_input(self, messages: list[MIDIMessage]) -> None:
        # NOTE: this runs in JACK's realtime thread

        frame_time = self.midi_input.jack_client.last_frame_time

        # Clear batch of app events for this processing run
        self.midi_process_input_app_events = []

        # Process incoming MIDI messages
        unprocessed: list[MIDIMessage] = []
        for message in messages:
            msg = mido.Message.from_bytes(message.message)
            if not self.process_message(msg):
                unprocessed.append(message)

        # Call consumers that want to be called at each processing tick
        if self.tick_consumers:
            sample_rate = self.midi_input.jack_client.samplerate
            timestamp_ns = frame_time * 1_000_000_000 // sample_rate
            for consumer in self.tick_consumers:
                consumer.on_tick(timestamp_ns)

        if unprocessed:
            self.midi_process_input_app_events.append(
                events.UnhandledMIDI(
                    frame_time=frame_time, messages=unprocessed
                )
            )

        if self.midi_process_input_app_events:
            asyncio.run_coroutine_threadsafe(
                self.send_app_events(self.midi_process_input_app_events),
                self.loop,
            )

    @override
    def midi_process_output(self) -> None:
        # NOTE: this runs in JACK's realtime thread, after midi_process_input
        if self.at_start:
            for deck in self.decks.values():
                deck.init()
            self.at_start = False

        for deck in self.decks.values():
            deck.update_leds()
