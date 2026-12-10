import asyncio
from typing import override, Unpack

import aiohttp

from pyeep.app.base import BaseApp, AppEventShutdown
from pyeep.models.messages import Message
from pyeep.nodes import PublicComponent, ComponentArgs
from nsfw.messages import RestimCommand


class Restim(PublicComponent):
    hub: "BaseApp"

    def __init__(self, *, addr: str, **kwargs: Unpack[ComponentArgs]) -> None:
        super().__init__(**kwargs)
        self.addr = addr
        self.tcode_ws: aiohttp.ClientWebSocketResponse | None = None
        self.connected_event = asyncio.Event()

    async def tcode_connect(self) -> None:
        """Connect to the server and handle message traffic."""
        async with aiohttp.ClientSession() as session:
            async with session.ws_connect(self.addr) as ws:
                try:
                    self.tcode_ws = ws
                    self.connected_event.set()
                    async for wsmsg in ws:
                        match wsmsg.type:
                            case aiohttp.WSMsgType.TEXT:
                                self.log.info("Received: %s", wsmsg.data)
                            case aiohttp.WSMsgType.CLOSE:
                                break
                            case _:
                                self.log.error(
                                    "received unexpected %s message %r",
                                    wsmsg.type,
                                    wsmsg,
                                )
                finally:
                    self.tcode_ws = None

    async def wait_connected(self) -> None:
        await self.connected_event.wait()

    @override
    async def init(self) -> None:
        await super().init()
        await self.start_task(self.tcode_task())

    async def tcode_task(self) -> None:
        await self.tcode_connect()
        await self.hub.main_event_queue.put(
            AppEventShutdown("Restim server disconnected")
        )

    async def set_channel(
        self, channel: str, value: float, duration: float = 0
    ) -> None:
        """
        Set the value of a channel.

        :param channel: channel name ("V0", "L0", ...)
        :param value: channel value
        :param duration: duration of the command in seconds
        """
        ivalue = round(value * 100000)
        if ivalue < 0:
            ivalue = 0
        elif ivalue > 99999:
            ivalue = 99999
        cmd = f"{channel}{ivalue:05d}"
        if duration > 0:
            cmd += f"I{round(duration * 1000)}"
        if self.tcode_ws is not None:
            self.log.info("Sending T-code %s", cmd)
            await self.tcode_ws.send_str(cmd)
        else:
            self.log.error("T-Code socket is not connected")

    async def send_tcode(
        self, channel: str, value: str, interval: float | None = None
    ) -> None:
        """
        Send a tcode to restim.

        :param channel: channel name ("V0", "L0", ...)
        :param value: channel value already encoded as TCode value
        :param duration: duration of the command in seconds
        """
        if self.tcode_ws is None:
            self.log.error("Restim T-Code socket is not connected")
            return

        cmd = f"{channel}{value}"
        if interval is not None:
            cmd += f"I{round(interval * 1000)}"
        self.log.debug("T-Code command: %s", cmd)
        await self.tcode_ws.send_str(cmd)

    def tcode_percent(self, value: float) -> str:
        """Format a value from 0 to 1 as tcode value."""
        if value >= 1.0:
            ival = 99999
        else:
            ival = round(value * 100000)
        return f"{ival:05d}"

    def tcode_int(self, value: float) -> str:
        """Format a value as integer."""
        return f"{round(value)}"

    async def send_tcode_alpha_beta(
        self, alpha: float, beta: float, interval: float | None = None
    ) -> None:
        """
        Set the (alpha, beta) position.

        :param alpha: alpha position from 0 to 1
        :param beta: beta position from 0 to 1
        """
        await self.send_tcode("L0", self.tcode_percent(alpha), interval)
        await self.send_tcode("L1", self.tcode_percent(beta), interval)

    async def send_tcode_volume(
        self, value: float, interval: float | None = None
    ) -> None:
        """
        Set the volume.

        :param value: volume in percentage (0 to 1)
        :param interval: change duration time (seconds)
        """
        await self.send_tcode("V0", self.tcode_percent(value), interval)

    async def send_tcode_carrier(
        self, value: int = 700, interval: float | None = None
    ) -> None:
        """
        Set the carrier frequency

        :param value: frequency in Hz
        :param interval: change duration time (seconds)
        """
        await self.send_tcode("C0", self.tcode_int(value), interval)

    async def send_tcode_pulse_freq(self, value: int = 700) -> None:
        """Set the pulse frequency (0, 100)."""
        await self.send_tcode("P0", self.tcode_int(value))

    async def send_tcode_pulse_width(self, value: int = 5) -> None:
        """Set the pulse width (4, 10)."""
        await self.send_tcode("P1", self.tcode_int(value))

    async def send_tcode_pulse_random(self, value: float = 0.1) -> None:
        """Set the pulse interval random, as percent (0, 1)."""
        await self.send_tcode("P2", self.tcode_percent(value))

    async def send_tcode_pulse_rise_time(self, value: int = 10) -> None:
        """Set the pulse pulse rise time (2, 20)."""
        await self.send_tcode("P3", self.tcode_int(value))

    @override
    async def receive(self, msg: Message) -> None:
        match msg:
            case RestimCommand():
                await self.set_channel(msg.channel, msg.value, msg.duration)
