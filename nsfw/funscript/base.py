from pathlib import Path


class FunscriptError(Exception):
    """An error when loading a funscript."""

    def __init__(self, path: Path, message: str) -> None:
        super().__init__(f"{path}: {message}")
        self.path = path
        self.message = message
