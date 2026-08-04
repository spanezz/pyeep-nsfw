import argparse
from typing import override, Unpack

from pyeep.app.base import BaseAppArgs
from pyeep.app.asynccmd import PromptSessionClientApp
from nsfw.restim.restim import Restim


class TCode(PromptSessionClientApp):
    """Send tcode commands over websocekt."""

    def __init__(self, **kwargs: Unpack[BaseAppArgs]) -> None:
        super().__init__(**kwargs)
        self.restim = Restim(name="restim", addr=self.args.ws, hub=self)

    @override
    @classmethod
    def argparser(
        self, description: str | None = None
    ) -> argparse.ArgumentParser:
        parser = super().argparser(description)
        parser.add_argument(
            "--ws",
            type=str,
            default="ws://[::1]:12346/tcode",
            help="Restim t-code websocket URL to connect to",
        )
        return parser

    @override
    async def init(self) -> None:
        await super().init()
        await self.add_component(self.restim)

    async def cmd_send(self, command: str) -> None:
        """Send a tcode command."""
        if self.restim.tcode_ws is not None:
            await self.restim.tcode_ws.send_str(command)
        else:
            self.log.error("T-Code socket is not connected")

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

    def tcode(
        self, channel: str, value: str, interval: float | None = None
    ) -> str:
        """
        Build a tcode to set the value of a channel.

        :param channel: the channel name
        :param value: target value (as string)
        :param interval: if given, time in seconds for the operation
        """
        cmd = f"{channel}{value}"
        if interval is not None:
            cmd += f"I{round(interval * 1000)}"
        return cmd

    async def send_tcode(
        self, channel: str, value: str, interval: float | None = None
    ) -> None:
        """Send a tcode to restim. See tcode for argument details."""
        if self.restim.tcode_ws is not None:
            cmd = self.tcode(channel, value, interval)
            self.log.info("T-Code command: %s", cmd)
            await self.restim.tcode_ws.send_str(cmd)
        else:
            self.log.error("T-Code socket is not connected")

    async def cmd_volume(
        self, value: float, interval: float | None = None
    ) -> None:
        """Send a tcode volume command."""
        await self.send_tcode("V0", self.tcode_percent(value), interval)

    async def cmd_alpha(
        self, value: float, interval: float | None = None
    ) -> None:
        """Send a tcode alpha command."""
        await self.send_tcode("L0", self.tcode_percent(value), interval)

    async def cmd_beta(
        self, value: float, interval: float | None = None
    ) -> None:
        """Send a tcode beta command."""
        await self.send_tcode("L1", self.tcode_percent(value), interval)

    async def cmd_carrier(
        self, value: float, interval: float | None = None
    ) -> None:
        """Send a tcode carrier command."""
        await self.send_tcode("C0", self.tcode_int(value), interval)


if __name__ == "__main__":
    TCode.run()
