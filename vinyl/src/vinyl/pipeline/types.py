"""Shared types for the scan pipeline (HANDOFF.md §6).

Geometry is always in pixels of the *original* uploaded image unless a field
says otherwise, so results can be drawn back onto the photo the user took.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Protocol

import numpy as np


class DetectionKind(StrEnum):
    LABEL_7 = "label_7"
    LABEL_12 = "label_12"
    SLEEVE_FRONT = "sleeve_front"
    SLEEVE_BACK = "sleeve_back"


@dataclass(frozen=True)
class Ellipse:
    """An ellipse in cv2.fitEllipse convention.

    `axes` are the two full axis lengths (not radii) and `angle_deg` is the
    rotation of the first axis, so the value round-trips through cv2.ellipse().
    """

    cx: float
    cy: float
    axes: tuple[float, float]
    angle_deg: float

    @property
    def major(self) -> float:
        return max(self.axes)

    @property
    def minor(self) -> float:
        return min(self.axes)

    @property
    def radius(self) -> float:
        """Radius of the circle this ellipse is a foreshortened view of."""
        return self.major / 2

    @property
    def eccentricity(self) -> float:
        """0 for a circle, approaching 1 as the view gets more oblique."""
        if self.major == 0:
            return 0.0
        return float(np.sqrt(1 - (self.minor / self.major) ** 2))

    @property
    def bbox(self) -> tuple[int, int, int, int]:
        """Axis-aligned (x, y, w, h) enclosing the ellipse."""
        r = self.major / 2
        x0, y0 = int(np.floor(self.cx - r)), int(np.floor(self.cy - r))
        x1, y1 = int(np.ceil(self.cx + r)), int(np.ceil(self.cy + r))
        return x0, y0, x1 - x0, y1 - y0


@dataclass
class Detection:
    """One physical record found within a scan."""

    kind: DetectionKind
    ellipse: Ellipse  # the label (for discs) or the sleeve outline
    confidence: float
    disc_radius: float | None = None  # estimated vinyl radius in px; None if not estimated
    homography: np.ndarray | None = None  # 3x3, original image -> rectified crop; set by rectify
    crop_path: Path | None = None

    @property
    def bbox(self) -> tuple[int, int, int, int]:
        return self.ellipse.bbox


# Fields the transcriber is asked for, in prompt order (HANDOFF.md §6.3, plus barcode
# for sleeves, which is what the matcher's second signal needs).
TRANSCRIPTION_FIELDS: tuple[str, ...] = (
    "label_name",
    "catalog_number",
    "barcode",
    "artist",
    "title_a",
    "title_b",
    "composer_credits",
    "publisher",
    "duration",
    "rpm",
    "stereo_mono",
    "promo_markings",
    "matrix_visible",
)


@dataclass(frozen=True)
class FieldRead:
    """One transcribed field: the verbatim text, or None if not literally visible."""

    value: str | None
    confidence: float


@dataclass
class Transcription:
    """Verbatim VLM output for one crop. Stored immutably; never edited, only re-run."""

    fields: dict[str, FieldRead]
    other_text: list[str] = field(default_factory=list)
    raw: dict = field(default_factory=dict)  # the parsed JSON exactly as the model returned it
    model_name: str = ""
    model_version: str | None = None
    latency_ms: int = 0

    def value(self, name: str) -> str | None:
        read = self.fields.get(name)
        return read.value if read else None


class Transcriber(Protocol):
    """Reads what is visible on a crop. Never identifies (HANDOFF.md §5, §6.3)."""

    name: str

    async def transcribe(self, crop: Path, kind: DetectionKind) -> Transcription: ...


@dataclass(frozen=True)
class Candidate:
    """A ranked Discogs release the transcription might be."""

    discogs_release_id: int
    title: str
    artist: str | None
    label: str | None
    catno: str | None
    year: int | None
    format: str | None
    thumb_url: str | None
    score: float
    matched_on: tuple[str, ...]  # which transcription fields produced the hit


class Matcher(Protocol):
    """Noisy transcription -> ranked Discogs candidates (HANDOFF.md §6.4).

    Behind a Protocol so the local data-dump implementation (phase 7) can swap in
    without touching the pipeline.
    """

    async def match(
        self, transcription: Transcription, kind: DetectionKind, crop: Path | None = None
    ) -> list[Candidate]: ...
