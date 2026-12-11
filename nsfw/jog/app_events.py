from typing import override

from pyeep.app.base import AppEvent


class AppEventPad(AppEvent):
    def __init__(self, *, deck: str) -> None:
        self.deck = deck


class AppEventPadValue(AppEventPad):
    def __init__(self, *, deck: str, name: str, value: int) -> None:
        super().__init__(deck=deck)
        self.name = name
        self.value = value

    @override
    def __str__(self) -> str:
        return f"val:{self.deck}:{self.name}:{self.value}"


class AppEventJogDial(AppEventPad):
    def __init__(
        self, *, deck: str, name: str, value: int, shift: bool
    ) -> None:
        super().__init__(deck=deck)
        self.name = name
        self.value = value
        self.shift = shift

    @override
    def __str__(self) -> str:
        return f"jog:{self.deck}:{self.name}:{self.value}"


class AppEventJogDialTouch(AppEventPad):
    def __init__(self, *, deck: str, touch: bool, shift: bool) -> None:
        super().__init__(deck=deck)
        self.touch = touch
        self.shift = shift

    @override
    def __str__(self) -> str:
        return f"touch:{self.deck}:{self.touch}:{self.shift}"


class AppEventButton(AppEventPad):
    def __init__(self, *, deck: str, name: str, on: bool) -> None:
        super().__init__(deck=deck)
        self.name = name
        self.on = on

    @override
    def __str__(self) -> str:
        return f"button:{self.deck}:{self.name}:{self.on}"


class AppEventPerformancePad(AppEventPad):
    def __init__(
        self, *, deck: str, number: int, tab: int, shift: bool, on: bool
    ) -> None:
        super().__init__(deck=deck)
        self.number = number
        self.tab = tab
        self.shift = shift
        self.on = on

    @override
    def __str__(self) -> str:
        return f"perfpad:{self.deck}:{self.number}:{self.tab}:{self.shift}:{self.on}"
