"""Synthetic 'loose 45s on a rug' photos with exact ground truth, for tests.

Not a substitute for the real golden set (bench/README.md); this only proves the
geometry code does what it claims on images whose answer is known.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

import cv2
import numpy as np

LABEL_COLOURS = [
    (235, 245, 245),  # white
    (40, 200, 240),  # yellow
    (40, 40, 210),  # red
    (190, 120, 30),  # blue
    (30, 120, 235),  # orange
    (200, 200, 200),  # grey
    (60, 170, 80),  # green
]


@dataclass(frozen=True)
class TruthRecord:
    cx: float
    cy: float
    label_r: float  # semi-major axis of the label as seen in the final image
    disc_r: float
    is_seven: bool


def rug(height: int, width: int, rng: random.Random) -> np.ndarray:
    base = np.array(rng.choice([(70, 90, 160), (90, 140, 170), (120, 150, 190), (60, 120, 90)]))
    noise = np.random.default_rng(rng.getrandbits(32)).normal(0, 18, (height, width, 3))
    img = np.clip(base + noise, 0, 255).astype(np.uint8)
    stripe_period = rng.randint(60, 140)
    ys = np.arange(height)[:, None]
    stripes = ((ys // stripe_period) % 2 == 0)[..., None] * 20
    return np.clip(img.astype(int) - stripes, 0, 255).astype(np.uint8)


def make_rug_photo(
    n_records: int = 50,
    size: tuple[int, int] = (1600, 1200),
    seed: int = 0,
    twelve_frac: float = 0.1,
    min_separation: float = 1.15,  # x disc radius; below ~1.5 neighbours cover part of a label
    perspective: float = 0.06,
    highlight: bool = True,
) -> tuple[np.ndarray, list[TruthRecord]]:
    rng = random.Random(seed)
    width, height = size
    img = rug(height, width, rng)
    disc_r7 = min(width, height) / 11.0
    placed: list[tuple[float, float, float, bool]] = []
    for _ in range(n_records * 40):
        if len(placed) >= n_records:
            break
        seven = rng.random() > twelve_frac
        r = disc_r7 if seven else disc_r7 * 300 / 175
        cx, cy = rng.uniform(r * 0.6, width - r * 0.6), rng.uniform(r * 0.6, height - r * 0.6)
        if all(
            np.hypot(cx - px, cy - py) >= min_separation * max(r, pr) for px, py, pr, _ in placed
        ):
            placed.append((cx, cy, r, seven))

    truth_circles = []
    for cx, cy, r, seven in placed:  # later ones draw on top
        _draw_record(img, cx, cy, r, seven, rng, highlight)
        truth_circles.append((cx, cy, (0.52 if seven else 0.33) * r, r, seven))

    h = _mild_perspective(width, height, perspective, rng)
    img = cv2.warpPerspective(img, h, (width, height), borderMode=cv2.BORDER_REPLICATE)
    truth = []
    for cx, cy, lr, r, seven in truth_circles:
        t = np.linspace(0, 2 * np.pi, 64, endpoint=False)
        ring = np.stack([cx + lr * np.cos(t), cy + lr * np.sin(t)], axis=1).reshape(-1, 1, 2)
        warped = cv2.perspectiveTransform(ring, h).reshape(-1, 2).astype(np.float32)
        (wcx, wcy), (a, b), _ = cv2.fitEllipse(warped)
        scale = max(a, b) / 2 / lr
        truth.append(TruthRecord(float(wcx), float(wcy), max(a, b) / 2, r * scale, seven))
    return img, truth


def _draw_record(img, cx, cy, r, seven, rng, highlight):
    c = (int(round(cx)), int(round(cy)))
    vinyl = tuple(int(v) for v in np.array((30, 28, 32)) + rng.randint(-6, 6))
    cv2.circle(img, c, int(round(r)), vinyl, -1, cv2.LINE_AA)
    # groove sheen: faint concentric rings, still well under the dark threshold
    for k in range(3, 10):
        rr = int(round(r * k / 10))
        cv2.circle(img, c, rr, tuple(v + 10 for v in vinyl), 1, cv2.LINE_AA)
    if highlight:  # a specular arc on the vinyl, brighter than the dark threshold
        cv2.ellipse(
            img, c, (int(r * 0.8), int(r * 0.8)), rng.uniform(0, 360), 0, 35, (120, 120, 120), 3
        )
    label_r = (0.52 if seven else 0.33) * r
    colour = rng.choice(LABEL_COLOURS)
    cv2.circle(img, c, int(round(label_r)), colour, -1, cv2.LINE_AA)
    # "text": dark arcs and lines on the label
    ink = (20, 20, 20)
    for _ in range(rng.randint(2, 5)):
        rr = int(label_r * rng.uniform(0.35, 0.85))
        start = rng.uniform(0, 360)
        cv2.ellipse(img, c, (rr, rr), 0, start, start + rng.uniform(20, 80), ink, 2, cv2.LINE_AA)
    if rng.random() < 0.5:  # a dark logo blob touching nothing important
        lx, ly = c[0] + int(label_r * 0.45), c[1] - int(label_r * 0.1)
        cv2.rectangle(img, (lx - 6, ly - 4), (lx + 6, ly + 4), ink, -1)
    hole_r = r * (0.217 if rng.random() < 0.4 else 0.043)  # big 45 hole or small spindle hole
    rug_px = tuple(int(v) for v in img[rng.randint(0, 5), rng.randint(0, 5)])
    cv2.circle(img, c, int(round(hole_r)), rug_px, -1, cv2.LINE_AA)


def _mild_perspective(width, height, amount, rng):
    src = np.float32([[0, 0], [width, 0], [width, height], [0, height]])
    jitter = lambda: rng.uniform(-amount, amount)  # noqa: E731
    dst = np.float32(
        [
            [width * jitter(), height * jitter()],
            [width * (1 + jitter()), height * jitter()],
            [width * (1 + jitter()), height * (1 + jitter())],
            [width * jitter(), height * (1 + jitter())],
        ]
    )
    return cv2.getPerspectiveTransform(src, dst)
