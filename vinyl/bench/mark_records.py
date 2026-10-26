"""Hand-mark the records in a photo: two clicks per record, centre then label edge.

    uv run bench/mark_records.py photos/rug1.jpg --out bench/golden/annotations/rug1.json [--size 7]

Keys:  u undo last click/record   7 / 1 set last record's size to 7" / 12"
       s save                     q save and quit

Needs a display (run it on the Mac, not in a container). The annotation file is
the ground truth for segmentation recall (bench/segmentation_recall.py) and the
source of the golden crops (bench/build_golden.py).
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Marker:
    """Pure state machine behind the clicks, so it can be tested without a window."""

    photo: str
    default_size: str | None = None
    records: list[dict] = field(default_factory=list)
    pending: tuple[float, float] | None = None

    def click(self, x: float, y: float) -> None:
        if self.pending is None:
            self.pending = (x, y)
            return
        cx, cy = self.pending
        r = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
        self.pending = None
        if r < 2:
            return  # a double click, not an edge
        self.records.append(
            {"id": len(self.records) + 1, "cx": cx, "cy": cy, "r": r, "size": self.default_size}
        )

    def undo(self) -> None:
        if self.pending is not None:
            self.pending = None
        elif self.records:
            self.records.pop()

    def set_size(self, size: str) -> None:
        if self.records:
            self.records[-1]["size"] = size

    def to_json(self) -> str:
        return json.dumps({"photo": self.photo, "records": self.records}, indent=1)

    @classmethod
    def load(cls, path: Path, default_size: str | None) -> Marker:
        data = json.loads(path.read_text())
        return cls(data["photo"], default_size, data["records"])


def run_window(image_path: Path, marker: Marker, out: Path, max_side: int = 1400) -> None:
    import cv2

    image = cv2.imread(str(image_path))
    if image is None:
        raise SystemExit(f"cannot read {image_path}")
    scale = min(1.0, max_side / max(image.shape[:2]))
    view = cv2.resize(image, None, fx=scale, fy=scale) if scale < 1 else image.copy()

    def redraw():
        frame = view.copy()
        for rec in marker.records:
            c = (int(rec["cx"] * scale), int(rec["cy"] * scale))
            cv2.circle(frame, c, int(rec["r"] * scale), (0, 220, 0), 2)
            cv2.putText(
                frame,
                f"{rec['id']}{rec['size'] or ''}",
                c,
                cv2.FONT_HERSHEY_SIMPLEX,
                0.6,
                (0, 220, 0),
                2,
            )
        if marker.pending:
            cv2.drawMarker(
                frame,
                (int(marker.pending[0] * scale), int(marker.pending[1] * scale)),
                (0, 0, 255),
                cv2.MARKER_CROSS,
                20,
                2,
            )
        cv2.imshow("mark records", frame)

    def on_mouse(event, x, y, flags, param):
        if event == cv2.EVENT_LBUTTONDOWN:
            marker.click(x / scale, y / scale)
            redraw()

    cv2.namedWindow("mark records")
    cv2.setMouseCallback("mark records", on_mouse)
    redraw()
    while True:
        key = cv2.waitKey(50) & 0xFF
        if key == ord("u"):
            marker.undo()
        elif key == ord("7"):
            marker.set_size("7")
        elif key == ord("1"):
            marker.set_size("12")
        elif key in (ord("s"), ord("q")):
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(marker.to_json())
            print(f"saved {len(marker.records)} records to {out}")
            if key == ord("q"):
                break
        else:
            continue
        redraw()
    cv2.destroyAllWindows()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("photo", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--size", choices=["7", "12"], help="default size for new records")
    args = parser.parse_args(argv)
    if args.out.exists():
        marker = Marker.load(args.out, args.size)
    else:
        rel = Path(os.path.relpath(args.photo.resolve(), args.out.resolve().parent))
        marker = Marker(str(rel), args.size)
    run_window(args.photo, marker, args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
