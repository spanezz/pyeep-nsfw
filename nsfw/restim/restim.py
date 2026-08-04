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

    @override
    async def receive(self, msg: Message) -> None:
        match msg:
            case RestimCommand():
                await self.set_channel(msg.channel, msg.value, msg.duration)
