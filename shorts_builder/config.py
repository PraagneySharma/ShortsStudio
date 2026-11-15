"""Centralized project paths and encoding/detection defaults."""
from dataclasses import dataclass
from pathlib import Path
import sys

# Frozen resource files live inside the PyInstaller bundle (_internal).
# User-created videos and output files must not be written into that bundle.
ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
def _data_root():
    """Keep user videos outside dist/ so rebuilding cannot remove them."""
    if not getattr(sys, "frozen", False):
        return ROOT
    binary_directory = Path(sys.executable).resolve().parent
    # For an executable built within this project, preserve existing data paths.
    if binary_directory.parent.name.lower() == "dist":
        project = binary_directory.parent.parent
        if (project / "docs" / "USER_GUIDE.md").is_file():
            return project
    # For a portable app moved elsewhere, use the user's Videos folder.
    return Path.home() / "Videos" / "Shorts Studio"


DATA_ROOT = _data_root()
SOURCE_DIRECTORY = DATA_ROOT / "source_videos"
OUTPUT_DIRECTORY = DATA_ROOT / "studio_output"
PREVIEW_DIRECTORY = DATA_ROOT / ".previews"

@dataclass(frozen=True)
class AnalysisSettings:
    minimum_seconds: float = 5.0
    target_seconds: float = 15.0
    maximum_seconds: float = 35.0

    def validate(self) -> None:
        if not 2 <= self.minimum_seconds < self.target_seconds <= self.maximum_seconds:
            raise ValueError("Expected 2 <= minimum < target <= maximum seconds.")

@dataclass(frozen=True)
class EncodingSettings:
    preset: str = "veryfast"
    crf: int = 20
    video_codec: str = "libx264"
    audio_codec: str = "aac"

    def validate(self) -> None:
        if not 0 <= self.crf <= 51:
            raise ValueError("CRF must be in the range 0–51.")
        if self.preset not in {"ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow"}:
            raise ValueError("Unsupported encoding preset.")
