"""Measure segmentation recall against hand-marked records (HANDOFF.md §11 step 4).

    uv run bench/segmentation_recall.py bench/golden/annotations/*.json [--overlay DIR]

Each annotation file is written by bench/mark_records.py and names its photo.
Prints recall, precision and 7"/12" classification accuracy per photo and in
total. With --overlay, writes a copy of each photo with detections in green,
misses in red and false positives in yellow, which is the fastest way to see
*why* something was missed.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from vinyl.pipeline.segment import find_labels
from vinyl.pipeline.types import Detection, DetectionKind


@dataclass(frozen=True)
class Marked:
    """One hand-marked record: label centre and radius in original pixels."""

    id: int
    cx: float
    cy: float
    r: float
    size: str | None = None  # "7" or "12" when the marker knew; None otherwise


@dataclass
class MatchResult:
    matched: list[tuple[Marked, Detection]]
    missed: list[Marked]
    false_positives: list[Detection]

    @property
    def recall(self) -> float:
        n = len(self.matched) + len(self.missed)
        return len(self.matched) / n if n else 0.0

    @property
    def precision(self) -> float:
        n = len(self.matched) + len(self.false_positives)
        return len(self.matched) / n if n else 0.0

    @property
    def size_accuracy(self) -> float | None:
        known = [(m, d) for m, d in self.matched if m.size in ("7", "12")]
        if not known:
            return None
        right = sum((d.kind is DetectionKind.LABEL_7) == (m.size == "7") for m, d in known)
        return right / len(known)


def match_detections(
    marked: list[Marked], detections: list[Detection], tolerance: float = 0.5
) -> MatchResult:
    """Greedy nearest-centre matching; a hit must be within tolerance x marked radius."""
    free = list(marked)
    matched, false_positives = [], []
    for det in sorted(detections, key=lambda d: -d.confidence):
        best, best_d = None, float("inf")
        for m in free:
            d = float(np.hypot(det.ellipse.cx - m.cx, det.ellipse.cy - m.cy))
            if d < best_d:
                best, best_d = m, d
        if best is not None and best_d <= tolerance * best.r:
            matched.append((best, det))
            free.remove(best)
        else:
            false_positives.append(det)
    return MatchResult(matched, free, false_positives)


def load_annotations(path: Path) -> tuple[Path, list[Marked]]:
    data = json.loads(path.read_text())
    photo = (
        (path.parent / data["photo"]).resolve()
        if not Path(data["photo"]).is_absolute()
        else Path(data["photo"])
    )
    marked = [Marked(r["id"], r["cx"], r["cy"], r["r"], r.get("size")) for r in data["records"]]
    return photo, marked


def draw_overlay(image, result: MatchResult) -> np.ndarray:
    out = image.copy()
    for _, det in result.matched:
        _ellipse(out, det, (0, 200, 0))
    for det in result.false_positives:
        _ellipse(out, det, (0, 220, 255))
    for m in result.missed:
        cv2.circle(out, (int(m.cx), int(m.cy)), int(m.r), (0, 0, 255), 4)
        cv2.putText(
            out, str(m.id), (int(m.cx), int(m.cy)), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 255), 3
        )
    return out


def _ellipse(img, det: Detection, colour):
    e = det.ellipse
    cv2.ellipse(
        img,
        (int(e.cx), int(e.cy)),
        (int(e.axes[0] / 2), int(e.axes[1] / 2)),
        e.angle_deg,
        0,
        360,
        colour,
        4,
    )
    cv2.putText(
        img,
        det.kind.value.split("_")[1],
        (int(e.cx), int(e.cy)),
        cv2.FONT_HERSHEY_SIMPLEX,
        1.0,
        colour,
        2,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("annotations", nargs="+", type=Path)
    parser.add_argument("--overlay", type=Path, help="directory for overlay images")
    args = parser.parse_args(argv)

    totals = MatchResult([], [], [])
    print(f"{'photo':40} {'marked':>6} {'found':>6} {'recall':>7} {'prec':>6} {'size acc':>8}")
    for ann_path in args.annotations:
        photo, marked = load_annotations(ann_path)
        image = cv2.imread(str(photo))
        if image is None:
            print(f"cannot read {photo}", file=sys.stderr)
            return 1
        result = match_detections(marked, find_labels(image))
        totals.matched += result.matched
        totals.missed += result.missed
        totals.false_positives += result.false_positives
        size_acc = "n/a" if result.size_accuracy is None else f"{result.size_accuracy:.2f}"
        found = len(result.matched) + len(result.false_positives)
        print(
            f"{photo.name:40} {len(marked):6d} {found:6d}"
            f" {result.recall:7.3f} {result.precision:6.3f} {size_acc:>8}"
        )
        if result.missed:
            print(f"   missed ids: {[m.id for m in result.missed]}")
        if args.overlay:
            args.overlay.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(
                str(args.overlay / f"{photo.stem}_overlay.jpg"), draw_overlay(image, result)
            )
    size_acc = "n/a" if totals.size_accuracy is None else f"{totals.size_accuracy:.2f}"
    marked_total = len(totals.matched) + len(totals.missed)
    found_total = len(totals.matched) + len(totals.false_positives)
    print(
        f"{'TOTAL':40} {marked_total:6d} {found_total:6d}"
        f" {totals.recall:7.3f} {totals.precision:6.3f} {size_acc:>8}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
