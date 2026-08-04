import asyncio
import argparse
from dataclasses import dataclass
from typing import override, Unpack

from pyeep.app.base import BaseAppArgs
from pyeep.app.asynccmd import PromptSessionClientApp
from nsfw.restim.restim import Restim
from nsfw.story.story import Story


class StoryPlayer(PromptSessionClientApp):
    """Play interactive estim stories."""

    def __init__(self, **kwargs: Unpack[BaseAppArgs]) -> None:
        super().__init__(**kwargs)
        self.restim = Restim(name="restim", addr=self.args.ws, hub=self)
        self.current_story: Story | None = None
        self.current_chapter: int | None = None
        self.chapter_task: asyncio.Task[None] | None = None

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
        parser.add_argument(
            "story", type=str, nargs="?", help="name of the story to play"
        )
        return parser

    @override
    async def init(self) -> None:
        await super().init()
        await self.add_component(self.restim)
        await self.restim.wait_connected()

    @override
    async def main(self) -> None:
        if self.args.story:
            await self.cmd_play(self.args.story)
        await super().main()

    def print(self, line: list[tuple[str, str]] | None = None) -> None:
        """Print formatted text."""
        self.interface.print(line)

    async def cmd_ls(self) -> None:
        """Show available stories."""
        for name, story_cls in Story.stories():
            self.print([("", name)])

    async def cmd_play(self, name: str) -> None:
        """Play a story."""
        if self.current_story is not None:
            await self.cmd_stop()

        for story_name, story_cls in Story.stories():
            if story_name == name:
                break
        else:
            self.interface.print_error("fStory {name!r} not found.")

        self.current_story = story_cls(self)
        self.print([("", self.current_story.__doc__.strip())])
        self._play_chapter(0)

    async def cmd_next(self, count: int = 1) -> None:
        """Move forward `count` chapters (default: 1)."""
        self._play_chapter(self.current_chapter + count)

    def _on_chapter_task_done(self, fut) -> None:
        self._chapter_done()

    def _stop_chapter(self) -> None:
        if self.chapter_task is not None:
            self.chapter_task.remove_done_callback(self._on_chapter_task_done)
            self.chapter_task.cancel()
            self.chapter_task = None

    def _play_chapter(self, idx: int) -> None:
        assert self.current_story is not None
        self._stop_chapter()
        if idx >= len(self.current_story.chapters):
            self.print([("", "End.")])
            return
        chapter = self.current_story.chapters[idx][1]
        self.print([("", chapter.__doc__.strip())])
        self.current_chapter = idx
        self.chapter_task = self.task_group.create_task(chapter())
        self.chapter_task.add_done_callback(self._on_chapter_task_done)

    def _chapter_done(self) -> None:
        self._play_chapter(self.current_chapter + 1)

    async def cmd_stop(self) -> None:
        """Stop the current story."""
        if self.current_story is None:
            return
        self._stop_chapter()
        self.current_story = None
        self.current_chapter = None


if __name__ == "__main__":
    StoryPlayer.run()
