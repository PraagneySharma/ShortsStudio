"""Types shared by UI, processing and workflows."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Boundary:
    seconds: float
    score: int
    evidence: str


@dataclass(frozen=True)
class Progress:
    """A determinate progress update; `fraction` is 0..1 for the current job."""
    fraction: float
    text: str

    def __str__(self):
        return f"{self.text}  ·  {round(max(0.0, min(1.0, self.fraction)) * 100)}%"


@dataclass
class Moment:
    """One "most replayed" section of a YouTube video.

    `start`/`end` are seconds in the original video. `heat` is the mean
    YouTube heatmap intensity (0..1) across the section; rank 1 is the hottest.
    """
    start: float
    end: float
    heat: float
    rank: int = 0
    file: Path | None = None        # downloaded section file
    file_offset: float = 0.0        # original-video second at which `file` begins
    words: list = field(default_factory=list)  # [{start, end, text}] in original-video seconds
    caption: str = ""
    music: Path | None = None       # royalty-free track played instead of the clip's own sound
    scene: tuple | None = None      # (start, end) of the continuous scene this clip sits in

    @property
    def duration(self) -> float:
        return self.end - self.start

    def text(self, limit=1200) -> str:
        return " ".join(w["text"] for w in self.words
                        if w["end"] > self.start and w["start"] < self.end)[:limit]

    def local_words(self):
        """Words shifted so 0 is the start of this moment."""
        return [{"start": max(0.0, w["start"] - self.start),
                 "end": min(self.duration, w["end"] - self.start),
                 "text": w["text"]}
                for w in self.words if w["end"] > self.start and w["start"] < self.end]
