import copy
import json
import logging
from collections.abc import Sequence
import datetime as dt
from pathlib import Path
from typing import NamedTuple, Self, TypedDict, NotRequired, Never

from .base import FunscriptError

log = logging.getLogger("restim.funscript")

CHANNEL_METADATA_NAMES: tuple[str, ...] = (
    "title",
    "creator",
    "description",
    "license",
    "notes",
    "script_url",
    "tags",
    "video_url",
)


class Action(NamedTuple):
    """An action in a single axis."""

    #: Time in milliseconds from the beginning of the funscript
    at: int
    #: Axis position at the given time
    pos: int


class AxisMetadataSerialized(TypedDict):
    """Contents of a serialized metadata dict."""

    type: str
    title: NotRequired[str]
    creator: NotRequired[str]
    description: NotRequired[str]
    license: NotRequired[str]
    notes: NotRequired[str]
    script_url: NotRequired[str]
    video_url: NotRequired[str]
    tags: NotRequired[list[str]]
    # TODO: what types are these?
    bookmarks: NotRequired[list[Never]]
    chapters: NotRequired[list[Never]]
    performers: NotRequired[list[str]]


class AxisMetadata:
    """Metadata from a funscript."""

    def __init__(
        self,
        title: str = "",
        creator: str = "",
        description: str = "",
        license: str = "",
        notes: str = "",
        script_url: str = "",
        video_url: str = "",
        tags: Sequence[str] = (),
        performers: Sequence[str] = (),
    ) -> None:
        #: Metadata
        self.title = title
        self.creator = creator
        self.description = description
        self.license = license
        self.notes = notes
        self.script_url = script_url
        self.tags: list[str] = list(tags)
        self.video_url = video_url
        self.performers: list[str] = list(performers)

    def to_funscript(self) -> AxisMetadataSerialized:
        return {
            "type": "basic",
            "title": self.title,
            "creator": self.creator,
            "description": self.description,
            "license": self.license,
            "notes": self.notes,
            "script_url": self.script_url,
            "tags": self.tags,
            "video_url": self.video_url,
            "performers": self.performers,
            # TODO
            "bookmarks": [],
            # TODO
            "chapters": [],
        }


class Axis:
    """A parsed funscript file for a single axis."""

    def __init__(
        self,
        name: str,
        metadata: AxisMetadata,
        actions: list[Action] | None = None,
    ) -> None:
        #: Axis name
        self.name = name
        #: AXis metadata
        self.metadata = metadata
        #: Axis actions
        self.actions: list[Action] = actions or []

    def extract(
        self, since: dt.timedelta | None, until: dt.timedelta | None
    ) -> Self:
        lower_bound = (
            int(since / dt.timedelta(milliseconds=1))
            if since is not None
            else None
        )
        upper_bound = (
            int(until / dt.timedelta(milliseconds=1))
            if until is not None
            else None
        )
        res = self.__class__(self.name, copy.deepcopy(self.metadata))
        for action in self.actions:
            if lower_bound is not None and lower_bound > action.at:
                continue
            if upper_bound is not None and upper_bound < action.at:
                continue
            if lower_bound is not None:
                res.actions.append(Action(action.at - lower_bound, action.pos))
            else:
                res.actions.append(action)
        return res

    def save(self, path: Path) -> None:
        """Write the axis data to the given file."""
        payload = {
            "version": "1.0",
            # TODO: inverted
            "inverted": False,
            # TODO: range
            "range": 100,
            "duration": self.actions[-1].at // 1000 if self.actions else 0,
            "actions": [{"at": a.at, "pos": a.pos} for a in self.actions],
            "metadata": self.metadata.to_funscript(),
        }
        with path.open("wt") as out:
            json.dump(payload, out)

    @classmethod
    def load(cls, path: Path, axis_name: str) -> Self:
        """Load an axis of data from a file."""
        with path.open("rt") as fd:
            raw = json.load(fd)

        # TODO: check inverted

        # Load axis metadata
        metadata = AxisMetadata(title=axis_name)
        for name in CHANNEL_METADATA_NAMES:
            if (action := raw.get(name)) is not None:
                setattr(metadata, name, action)

        # Load axis data
        actions: list[Action] = []
        for action in raw["actions"]:
            actions.append(Action(at=action["at"], pos=action["pos"]))

        return cls(axis_name, metadata, actions)


class AxisIter:
    """Consume actions from an axis, one at a time."""

    def __init__(self, axis: Axis) -> None:
        self.axis = axis
        self.pos = 0

    @property
    def name(self) -> str:
        """Return the axis name."""
        return self.axis.name

    def peek(self) -> Action | None:
        """Look at the first action not yet read, if present."""
        if self.pos >= len(self.axis.actions):
            return None
        return self.axis.actions[self.pos]

    def pop(self) -> Action:
        """Move past the first action."""
        try:
            return self.axis.actions[self.pos]
        finally:
            self.pos += 1

    def pop_time_ms(self, time_ms: int) -> None:
        """Move past the first action if it matches time_ms."""
        if self.pos >= len(self.axis.actions):
            return
        if self.axis.actions[self.pos].at == time_ms:
            self.pos += 1
