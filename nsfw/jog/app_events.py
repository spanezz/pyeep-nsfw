from typing import override

from pyeep.app.base import AppEvent


class AppEventPad(AppEvent):
    def __init__(self, *, pad: str) -> None:
        self.pad = pad


class AppEventPadValue(AppEventPad):
    def __init__(self, *, pad: str, name: str, value: int) -> None:
        super().__init__(pad=pad)
        self.name = name
        self.value = value

    @override
    def __str__(self) -> str:
        return f"val:{self.pad}:{self.name}:{self.value}"


class AppEventJogDial(AppEventPad):
    def __init__(self, *, pad: str, name: str, value: int) -> None:
        super().__init__(pad=pad)
        self.name = name
        self.value = value

    @override
    def __str__(self) -> str:
        return f"jog:{self.pad}:{self.name}:{self.value}"


class AppEventJogDialTouch(AppEventPad):
    def __init__(self, *, pad: str, touch: bool, shift: bool) -> None:
        super().__init__(pad=pad)
        self.touch = touch
        self.shift = shift

    @override
    def __str__(self) -> str:
        return f"touch:{self.pad}:{self.touch}:{self.shift}"


class AppEventButton(AppEventPad):
    def __init__(self, *, pad: str, name: str, on: bool) -> None:
        super().__init__(pad=pad)
        self.name = name
        self.on = on

    @override
    def __str__(self) -> str:
        return f"button:{self.pad}:{self.name}:{self.on}"


class AppEventPerformancePad(AppEventPad):
    def __init__(self, *, pad: str, number: int, shift: int, on: bool) -> None:
        super().__init__(pad=pad)
        self.number = number
        self.shift = shift
        self.on = on

    @override
    def __str__(self) -> str:
        return f"perfpad:{self.pad}:{self.number}:{self.shift}:{self.on}"
