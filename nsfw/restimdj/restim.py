from nsfw.restim.restim import Restim


class Mixer:
    """Send parameter change commands to restim."""

    # TODO: also log a trace of them, to be converted to a funscript
    def __init__(self, restim: Restim) -> None:
        self.restim = restim

    async def set_alpha_beta(self, alpha: float, beta: float) -> None:
        await self.restim.send_tcode_alpha_beta(alpha, beta)

    async def set_volume(self, volume: float) -> None:
        await self.restim.send_tcode_volume(volume)


class DeckOutput:
    """Manage the output of a deck control."""

    def __init__(self, mixer: Mixer) -> None:
        self.mixer = mixer
        self.last_alpha: float | None = None
        self.last_beta: float | None = None
        self.last_volume: float | None = None

    async def set_alpha_beta(self, alpha: float, beta: float) -> None:
        if alpha == self.last_alpha and beta == self.last_beta:
            return
        self.last_alpha = alpha
        self.last_beta = beta
        await self.mixer.set_alpha_beta(alpha, beta)

    async def set_volume(self, volume: float) -> None:
        if volume == self.last_volume:
            return
        self.last_volume = volume
        await self.mixer.set_volume(volume)
