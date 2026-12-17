import abc
import logging
import asyncio
from typing import override, Protocol
from collections import defaultdict

import mido

from pyeep.app.base import AppEvent
from pyeep.midisynth.jack import MIDIInputHandler, MIDIOutputHandler
from pyeep.midisynth.messages import MIDIMessage

from . import events


class VmeterSource(Protocol):
    """Interface for vmeter information sources."""

    def get_last_volume(self) -> float:
        """Return the last known volume value."""


class NoteConsumer(abc.ABC):
    """Interface for reacting to MIDI note events."""

    @abc.abstractmethod
    def on_note(
        self, channel: int, note: int, on: bool
    ) -> list[AppEvent] | None:
        """Handle a note on/off event."""

    @abc.abstractmethod
    def channels(self) -> list[int]:
        """List channels associated to this consumer."""

    @abc.abstractmethod
    def notes(self) -> list[int]:
        """List notes associated to this consumer."""


class ControlConsumer(abc.ABC):
    """Interface for reacting to MIDI control change events."""

    @abc.abstractmethod
    def on_control(
        self, channel: int, control: int, value: int
    ) -> list[AppEvent] | None:
        """Handle a midi control_change event."""

    @abc.abstractmethod
    def channels(self) -> list[int]:
        """List channels associated to this consumer."""

    @abc.abstractmethod
    def controls(self) -> list[int]:
        """List controls associated to this consumer."""


class Value16(ControlConsumer, abc.ABC):
    def __init__(
        self,
        name: str,
        channel: int,
        control: int,
        # ref: int | None = None,
    ) -> None:
        self.name = name
        self.channel = channel
        self.control = control
        self.hi = 0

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

    @override
    def channels(self) -> list[int]:
        return [self.channel]

    @override
    def controls(self) -> list[int]:
        return [self.control, self.control + 32]


class EffectsControl:
    def __init__(self, deck: "Deck") -> None:
        self.deck = deck

    def active_keys(self) -> list[str]:
        return [pad.key for pad in self.deck.active_tab.pads if pad.active]


class Tempo(Value16, EffectsControl):
    def __init__(self, deck: "Deck") -> None:
        Value16.__init__(self, "tempo", deck.idx, 0)
        EffectsControl.__init__(self, deck)

    @override
    def make_event(self, raw: int) -> events.DJ:
        value = (8192 - raw) / 8192.0
        return events.EffectsTempo(
            deck=self.deck.name, keys=self.active_keys(), value=value
        )


class Trim(Value16, EffectsControl):
    def __init__(self, deck: "Deck") -> None:
        Value16.__init__(self, "trim", deck.idx, 4)
        EffectsControl.__init__(self, deck)

    @override
    def make_event(self, raw: int) -> events.DJ:
        value = raw / 16384.0
        return events.EffectsGain(
            deck=self.deck.name, keys=self.active_keys(), value=value
        )


class Volume(Value16):
    def __init__(self, deck: "Deck") -> None:
        super().__init__("volume", deck.idx, 19)
        self.deck = deck

    @override
    def make_event(self, raw: int) -> events.DJ:
        value = raw / 16384.0
        return events.Volume(deck=self.deck.name, value=value)


class PitchPot(Value16):
    def __init__(self, deck: "Deck", name: str, control: int) -> None:
        super().__init__(name, deck.idx, control)
        self.deck = deck

    @override
    def make_event(self, raw: int) -> events.DJ:
        value = (raw - 8192) / 8192.0
        return events.DeckValueRelative(
            deck=self.deck.name, name=self.name, value=value
        )


class CFX(Value16):
    def __init__(self, deck: "Deck") -> None:
        super().__init__("cfx", 6, 23 + deck.idx)
        self.deck = deck

    @override
    def make_event(self, raw: int) -> events.DJ:
        value = (raw - 8192) / 8192.0
        return events.DeckValueRelative(
            deck=self.deck.name, name=self.name, value=value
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

    @override
    def channels(self) -> list[int]:
        return [self.channel]

    def event(self, on: bool) -> None:
        """Hook to trigger extra action on press/release."""
        pass

    @override
    def on_note(
        self, channel: int, note: int, on: bool
    ) -> list[AppEvent] | None:
        self.event(on)
        return [events.DeckButton(deck=self.deck.name, name=self.name, on=on)]

    @override
    def notes(self) -> list[int]:
        return [self.note]


class ShiftButton(DeckButton):
    @override
    def event(self, on: bool) -> None:
        self.deck.shift = on


class PlayPauseButton(DeckButton):
    def __init__(
        self,
        deck: "Deck",
    ) -> None:
        self.deck = deck
        self.name = "play/pause"
        self.channel = deck.idx
        self.paused: bool = False
        self.just_paused: bool = False

    @override
    def channels(self) -> list[int]:
        return [self.channel]

    def make_events(self) -> list[AppEvent]:
        return [events.Pause(deck=self.deck.name, paused=self.paused)]

    @override
    def on_note(
        self, channel: int, note: int, on: bool
    ) -> list[AppEvent] | None:
        shift = note == 14
        if shift:
            self.paused = not self.paused
            return self.make_events()

        if on:
            if not self.paused:
                self.paused = True
                self.just_paused = True
                return self.make_events()
        else:
            if self.paused:
                if self.just_paused:
                    self.just_paused = False
                else:
                    self.paused = False
                    return self.make_events()

        return []

    @override
    def notes(self) -> list[int]:
        return [11, 14]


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
        deck.flx4.add_note_consumer(self)
        self.pads: list["PerformancePad"] = []
        for padidx in range(8):
            pad = PerformancePad(self, padidx)
            self.pads.append(pad)
            deck.flx4.add_note_consumer(pad)

    @override
    def channels(self) -> list[int]:
        return [self.channel]

    @override
    def notes(self) -> list[int]:
        return [self.note]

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
        self.deck.flx4.set_led_old(self.deck.idx, self.note, True)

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

    def toggle_active(self) -> None:
        self.active = not self.active
        self.set_led(False, self.active)
        self.selected = self.active
        self.set_led(True, self.selected)

    def toggle_selected(self) -> bool:
        if not self.active:
            return False
        self.selected = not self.selected
        self.set_led(True, self.selected)
        return True

    @override
    def on_note(
        self, channel: int, note: int, on: bool
    ) -> list[AppEvent] | None:
        # React only on button press, ignore release
        if not on:
            return []
        shift = channel != self.base_channel
        if shift:
            self.toggle_selected()
            # No event needs to be fired for selection toggle
        else:
            self.toggle_active()
            if self.active:
                # If activated: start animation
                return [
                    events.EffectStart(
                        deck=self.tab.deck.name,
                        key=self.key,
                        bank=self.tab.effects_bank,
                        name=str(self.pad),
                    )
                ]
            else:
                # If deactivated: stop animation
                return [
                    events.EffectStop(deck=self.tab.deck.name, key=self.key)
                ]
        return []

    def set_led(self, shift: bool, on: bool) -> None:
        # This also works
        # self.deck.flx4.set_led_old(channel, note, self.active[int(shift)])
        byte0 = 0x97 + int(shift) + self.tab.deck.idx * 2
        self.tab.deck.flx4.set_led((byte0, self.note), on)

    @override
    def channels(self) -> list[int]:
        base = self.base_channel
        return [base, base + 1]

    @override
    def notes(self) -> list[int]:
        return [self.note]


class JogDial(ControlConsumer, NoteConsumer):
    def __init__(self, deck: "Deck", channel: int) -> None:
        self.deck = deck
        self.channel = channel
        #: True if held
        self.held: bool = False

    @override
    def on_control(
        self, channel: int, control: int, value: int
    ) -> list[AppEvent] | None:
        match control:
            case 33:
                return [
                    events.JogDial(
                        deck=self.deck.name,
                        name="side",
                        value=self.delta(value),
                        shift=self.deck.shift,
                    )
                ]
            case 34 | 41:
                return [
                    events.JogDial(
                        deck=self.deck.name,
                        name="top",
                        value=self.delta(value),
                        shift=False,
                    )
                ]
        return None

    @override
    def channels(self) -> list[int]:
        return [self.channel]

    @override
    def controls(self) -> list[int]:
        return [33, 34, 41]

    @override
    def on_note(
        self, channel: int, note: int, on: bool
    ) -> list[AppEvent] | None:
        match note:
            case 54:
                self.held = on
                return [
                    events.JogDialTouch(
                        deck=self.deck.name, touch=on, shift=False
                    )
                ]
            case 103:
                self.held = on
                return [
                    events.JogDialTouch(
                        deck=self.deck.name, touch=on, shift=True
                    )
                ]
        return None

    @override
    def notes(self) -> list[int]:
        return [54, 103]

    def delta(self, value: int) -> int:
        if value <= 0x3F:
            return 0x3F - value - 1
        elif value >= 0x41:
            return value - 0x41 + 1
        else:
            return 0

    # TODO: currently unhandled
    # @override
    # async def on_event(self, evt: events.Deck) -> bool:
    #     match evt:
    #         case events.JogDialTouch():
    #             self.set_hold(evt.touch)
    #             if evt.shift:
    #                 self.freq = 0.0
    #             return True
    #         case events.JogDial():
    #             self.jog_dial_command(evt.name, evt.value, evt.shift)
    #             return True
    #         case events.DeckButton():
    #             match evt.name:
    #                 case "shift cue":
    #                     if evt.on:
    #                         self.cue_phi = self.phi
    #                         self.log.info("angle saved for cue button")
    #                     return True
    #                 case "cue":
    #                     if evt.on:
    #                         self.set_phi(self.cue_phi)
    #                         self.log.info("angle restored by cue button")
    #                     return True
    #     return False

    # Circle
    # def jog_dial_command(self, name: str, value: int, shift: bool) -> None:
    #     match name:
    #         case "side":
    #             if shift:
    #                 self.r = numpy.clip(self.r + value / 360, 0, 1)
    #             else:
    #                 self.freq += value / 720
    #         case "top":
    #             self.set_phi(self.phi + value / 720 * 2 * math.pi)

    # Radius
    # @override
    # def jog_dial_command(self, name: str, value: int, shift: bool) -> None:
    #     match name:
    #         case "side":
    #             if shift:
    #                 self.angle += value / 720
    #             else:
    #                 self.freq += value / 720
    #                 if self.freq < 0:
    #                     self.freq = 0
    #             return
    #     super().jog_dial_command(name, value, shift)


class Deck:
    def __init__(self, flx4: "FLX4", name: str, idx: int) -> None:
        self.flx4 = flx4
        self.name = name
        self.idx = idx
        self.jog_dial = JogDial(self, idx)
        self.shift: bool = False
        flx4.add_control_consumer(self.jog_dial)
        flx4.add_note_consumer(self.jog_dial)
        flx4.add_control_consumer(Volume(self))
        flx4.add_control_consumer(PitchPot(self, "hi", 7))
        flx4.add_control_consumer(PitchPot(self, "mid", 11))
        flx4.add_control_consumer(PitchPot(self, "low", 15))

        # Initialize performance pads
        self.tabs: list[PerformancePadTab] = [
            PerformancePadTab(self, 0, "polar"),
            PerformancePadTab(self, 1, "power"),
        ]
        for tabidx in range(2, 8):
            self.tabs.append(PerformancePadTab(self, tabidx))
        self.active_tab: PerformancePadTab = self.tabs[0]

        # Controls that work on the selected pads in the current tab
        flx4.add_control_consumer(Tempo(self))
        flx4.add_control_consumer(Trim(self))

        flx4.add_note_consumer(ShiftButton(self, "shift", idx, 63))
        flx4.add_note_consumer(DeckButton(self, "cue", idx, 12))
        flx4.add_note_consumer(DeckButton(self, "shift cue", idx, 72))
        flx4.add_note_consumer(PlayPauseButton(self))
        flx4.add_control_consumer(CFX(self))

    @override
    def __str__(self) -> str:
        return self.name

    def clear_leds(self) -> None:
        self.tabs[0].set_active()
        for tabidx in range(4):
            for padidx in range(8):
                for shift in 0, 1:
                    byte0 = 0x97 + shift + self.idx * 2
                    byte1 = padidx + tabidx * 16
                    self.flx4.set_led((byte0, byte1), False)

    def set_vmeter(self, value: float) -> None:
        """Set the value of the vmeter."""
        self.flx4.set_vmeter(self.idx, value)


class FLX4(MIDIInputHandler, MIDIOutputHandler):
    """Copy messages from JACK to the main event loop."""

    def __init__(
        self,
        *,
        name: str = "FLX4",
        queue: asyncio.Queue[AppEvent],
        loop: asyncio.AbstractEventLoop,
        vmeter_source: VmeterSource,
    ) -> None:
        super().__init__(name=name)
        self.queue = queue
        self.loop = loop
        self.vmeter_source = vmeter_source
        #: Mapping of channel numbers to [control number, consumer]
        self.control_consumers: dict[int, dict[int, ControlConsumer]] = (
            defaultdict(dict)
        )
        #: Mapping of channel numbers to [note number, consumer]
        self.note_consumers: dict[int, dict[int, NoteConsumer]] = defaultdict(
            dict
        )
        self.deck0 = Deck(self, "left", 0)
        self.deck1 = Deck(self, "right", 1)
        self.at_start: bool = True

    def add_control_consumer(self, consumer: ControlConsumer) -> None:
        for channel in consumer.channels():
            for control in consumer.controls():
                self.control_consumers[channel][control] = consumer

    def add_note_consumer(self, consumer: NoteConsumer) -> None:
        for channel in consumer.channels():
            for note in consumer.notes():
                self.note_consumers[channel][note] = consumer

    def clear_leds(self) -> None:
        self.deck0.clear_leds()
        self.deck1.clear_leds()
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
        assert self.vmeter_source is not None

        # Read last sent volume from RestimControl and send it to vmeter
        # TODO: control separate decks separately
        if (last_volume := self.vmeter_source.get_last_volume()) is None:
            return

        self.deck0.set_vmeter(last_volume)
        self.deck1.set_vmeter(last_volume)

    @override
    def midi_process_output(self) -> None:
        if self.at_start:
            self.clear_leds()
            self.at_start = False

        if self.vmeter_source is not None:
            self.update_vmeter()
