"""Cut the golden-set crops from the rug photos and scaffold the ground-truth file.

    uv run bench/build_golden.py bench/golden/annotations/*.json

For every hand-marked record (bench/mark_records.py) this writes a 640x640
rectified crop to bench/golden/crops/<photo>_<id>.png. Where the segmenter found
the same record its fitted ellipse is used (better rectification); otherwise the
marked circle is. Then it appends a row per new crop to ground_truth.jsonl with
every field null and "verified": false.

The ground truth is filled in BY HAND, looking at the crop (and the physical
record if needed): copy exactly what is printed, leave null for what is not,
then set "verified": true. Unverified rows are ignored by the scorer. Do not fill
it from a model's output, or the benchmark measures agreement, not accuracy.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import cv2

from score import load_jsonl
from segmentation_recall import load_annotations, match_detections
from vinyl.pipeline.rectify import rectify
from vinyl.pipeline.segment import find_labels
from vinyl.pipeline.types import TRANSCRIPTION_FIELDS, Ellipse

GOLDEN = Path(__file__).parent / "golden"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("annotations", nargs="+", type=Path)
    parser.add_argument("--crops", type=Path, default=GOLDEN / "crops")
    parser.add_argument("--truth", type=Path, default=GOLDEN / "ground_truth.jsonl")
    parser.add_argument("--size", type=int, default=640)
    args = parser.parse_args(argv)

    args.crops.mkdir(parents=True, exist_ok=True)
    existing = set()
    if args.truth.exists():
        existing = {r["crop"] for r in load_jsonl(args.truth)}

    new_rows = []
    for ann_path in args.annotations:
        photo, marked = load_annotations(ann_path)
        image = cv2.imread(str(photo))
        if image is None:
            print(f"cannot read {photo}", file=sys.stderr)
            return 1
        by_mark = {m.id: det for m, det in match_detections(marked, find_labels(image)).matched}
        for m in marked:
            det = by_mark.get(m.id)
            ellipse = det.ellipse if det else Ellipse(m.cx, m.cy, (2 * m.r, 2 * m.r), 0.0)
            crop, _ = rectify(image, ellipse, size=args.size)
            name = f"{photo.stem}_{m.id:02d}.png"
            cv2.imwrite(str(args.crops / name), crop)
            if name in existing:
                continue
            kind = "label_12" if m.size == "12" else "label_7"
            new_rows.append(
                {
                    "crop": name,
                    "photo": photo.name,
                    "record_id": m.id,
                    "kind": kind,
                    "verified": False,
                    "fields": dict.fromkeys(TRANSCRIPTION_FIELDS),
                    "notes": "",
                }
            )
        print(f"{photo.name}: {len(marked)} crops ({len(by_mark)} from segmenter ellipses)")

    with args.truth.open("a") as fh:
        for row in new_rows:
            fh.write(json.dumps(row) + "\n")
    print(f"{len(new_rows)} new ground-truth rows appended to {args.truth}; fill them in by hand.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
