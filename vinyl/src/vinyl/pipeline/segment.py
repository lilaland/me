"""Find record labels in a photo (HANDOFF.md §6.1).

A label is a bright or coloured disc surrounded by near-black vinyl, so it shows
up as a *hole* in the dark-pixel mask. Working from holes rather than from
saturated blobs means white and grey labels (promos, many 70s labels) are found
too, and a coloured rug behind the records does not matter.

Pure OpenCV on the CPU. A fine-tuned segmentation model is the v2 upgrade once
a few hundred confirmed detections exist; do not start there.

Known gaps for v1: coloured or clear vinyl (no dark ring), and sleeves (§9
phase 5, quad detection) are not handled here.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from .types import Detection, DetectionKind, Ellipse


@dataclass(frozen=True)
class SegmentParams:
    max_side: int = 1600  # working resolution; geometry is scaled back to the original
    dark_v_max: int = 70  # HSV value below which a pixel counts as vinyl (0..255)
    min_label_radius_frac: float = 0.012  # of the working image's short side
    max_label_radius_frac: float = 0.25
    min_solidity: float = 0.6  # cheap pre-filter on contour area / hull area
    inlier_tolerance: float = 0.06  # x label radius; outline points this close lie "on" the ellipse
    min_arc_support: float = 0.5  # share of the hole's outline that lies on the fitted ellipse
    min_arc_coverage: float = 0.5  # share of 360 degrees the visible arc spans
    max_eccentricity: float = 0.85  # reject very oblique or non-elliptical holes
    ring_factor: float = 1.12  # sample a ring this far out (x label radius) to confirm vinyl
    min_ring_dark: float = 0.6  # fraction of that ring that must be vinyl-dark
    seven_twelve_ratio: float = 0.42  # label_r / disc_r above this is a 7" (≈0.5 vs ≈0.33)
    n_rays: int = 72


def dark_mask(image_bgr: np.ndarray, v_max: int) -> np.ndarray:
    """Binary mask (255 = vinyl-dark) with small specks removed."""
    blurred = cv2.GaussianBlur(image_bgr, (5, 5), 0)
    value = cv2.cvtColor(blurred, cv2.COLOR_BGR2HSV)[..., 2]
    mask = ((value < v_max).astype(np.uint8)) * 255
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)  # bridge sheen specks in the vinyl
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)  # drop dark specks and label text
    return mask


def find_labels(image_bgr: np.ndarray, params: SegmentParams | None = None) -> list[Detection]:
    """Return one Detection per label found, in rough reading order, original-image pixels."""
    params = params or SegmentParams()
    if image_bgr.ndim == 2:
        image_bgr = cv2.cvtColor(image_bgr, cv2.COLOR_GRAY2BGR)
    height, width = image_bgr.shape[:2]
    scale = min(1.0, params.max_side / max(height, width))
    work = (
        cv2.resize(image_bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        if scale < 1.0
        else image_bgr
    )
    mask = dark_mask(work, params.dark_v_max)

    short_side = min(mask.shape)
    min_r = params.min_label_radius_frac * short_side
    max_r = params.max_label_radius_frac * short_side

    found: list[tuple[Ellipse, float, float | None]] = []
    for contour in _label_holes(mask, min_r, max_r, params):
        fit = _fit_arc(contour, params)
        if fit is None:
            continue
        ellipse, support = fit
        if ellipse.eccentricity > params.max_eccentricity:
            continue
        if not (min_r <= ellipse.radius <= max_r):
            continue
        if (
            _ring_dark_fraction(mask, ellipse, params.ring_factor, params.n_rays)
            < params.min_ring_dark
        ):
            continue  # no vinyl around it: a bright patch on the rug, not a label
        disc_r = _disc_radius(mask, ellipse, params.n_rays)
        found.append((ellipse, round(float(support), 3), disc_r))

    detections = [
        Detection(
            kind=_kind(ellipse.radius, disc_r, params.seven_twelve_ratio),
            ellipse=_scaled(ellipse, 1 / scale),
            confidence=confidence,
            disc_radius=None if disc_r is None else disc_r / scale,
        )
        for ellipse, confidence, disc_r in _dedupe(found)
    ]
    return _reading_order(detections)


def _label_holes(mask: np.ndarray, min_r: float, max_r: float, params: SegmentParams):
    """Outlines of holes in the dark mask that could be labels, in mask coordinates."""
    # A one-pixel dark border closes the ring around records cut off by the image edge.
    padded = cv2.copyMakeBorder(mask, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=255)
    contours, hierarchy = cv2.findContours(padded, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    if hierarchy is None:
        return
    min_area, max_area = np.pi * min_r**2 * 0.5, np.pi * max_r**2 * 1.5
    for contour, (_, _, _, parent) in zip(contours, hierarchy[0], strict=True):
        if parent < 0 or len(contour) < 5:
            continue  # outer boundary of a dark region, not a hole in one
        area = cv2.contourArea(contour)
        if not (min_area <= area <= max_area):
            continue
        hull_area = cv2.contourArea(cv2.convexHull(contour))
        if hull_area <= 0 or area / hull_area < params.min_solidity:
            continue
        yield contour - 1  # undo the padding offset


def _fit(points: np.ndarray) -> Ellipse | None:
    if len(points) < 5:
        return None
    (cx, cy), (w, h), angle = cv2.fitEllipse(points)
    if not (np.isfinite([cx, cy, w, h, angle]).all()) or min(w, h) <= 0:
        return None
    return Ellipse(float(cx), float(cy), (float(w), float(h)), float(angle))


def _fit_arc(contour: np.ndarray, params: SegmentParams) -> tuple[Ellipse, float] | None:
    """Fit an ellipse to the part of a hole's outline that is actually a label edge.

    A record lying on top of this one takes a bite out of the hole, and a straight
    cut appears where the frame edge is. Fitting the convex hull first and then
    refitting on the outline points that lie on that ellipse drops the bite, so the
    centre and radius come from the visible arc alone. Returns the ellipse and the
    share of the outline it explains (the detection confidence), or None when too
    little of the outline is elliptical or the visible arc is too short.
    """
    pts = contour.reshape(-1, 2).astype(np.float64)
    ellipse = _fit(cv2.convexHull(contour))
    if ellipse is None:
        return None
    for _ in range(2):
        inliers = _on_ellipse(pts, ellipse, params.inlier_tolerance)
        if inliers.sum() < 5:
            return None
        refit = _fit(pts[inliers].astype(np.float32).reshape(-1, 1, 2))
        if refit is None:
            return None
        ellipse = refit
    inliers = _on_ellipse(pts, ellipse, params.inlier_tolerance)
    support = float(inliers.mean())
    if support < params.min_arc_support:
        return None
    u, v = _normalized(pts[inliers], ellipse)
    bins = np.floor((np.arctan2(v, u) + np.pi) / (2 * np.pi) * 36).astype(int) % 36
    coverage = len(np.unique(bins)) / 36
    if coverage < params.min_arc_coverage:
        return None
    return ellipse, support


def _normalized(pts: np.ndarray, e: Ellipse) -> tuple[np.ndarray, np.ndarray]:
    """Coordinates in the frame where the ellipse is the unit circle."""
    theta = np.deg2rad(e.angle_deg)
    c, s = np.cos(theta), np.sin(theta)
    dx, dy = pts[:, 0] - e.cx, pts[:, 1] - e.cy
    return (c * dx + s * dy) / (e.axes[0] / 2), (-s * dx + c * dy) / (e.axes[1] / 2)


def _on_ellipse(pts: np.ndarray, e: Ellipse, tolerance: float) -> np.ndarray:
    u, v = _normalized(pts, e)
    return np.abs(np.hypot(u, v) - 1.0) <= tolerance


def _ring_dark_fraction(mask: np.ndarray, label: Ellipse, factor: float, n: int) -> float:
    """Share of points on the label's outline scaled by `factor` that are vinyl-dark.

    Points outside the image are not counted either way (records cut by the frame).
    """
    height, width = mask.shape
    theta = np.deg2rad(label.angle_deg)
    a, b = label.axes[0] / 2 * factor, label.axes[1] / 2 * factor
    t = np.linspace(0, 2 * np.pi, n, endpoint=False)
    xs = label.cx + a * np.cos(t) * np.cos(theta) - b * np.sin(t) * np.sin(theta)
    ys = label.cy + a * np.cos(t) * np.sin(theta) + b * np.sin(t) * np.cos(theta)
    xi, yi = np.round(xs).astype(int), np.round(ys).astype(int)
    inside = (xi >= 0) & (xi < width) & (yi >= 0) & (yi < height)
    if inside.sum() < n / 3:
        return 0.0
    return float(np.mean(mask[yi[inside], xi[inside]] > 0))


def _disc_radius(mask: np.ndarray, label: Ellipse, n_rays: int) -> float | None:
    """Estimate the vinyl disc radius around a label, in mask pixels.

    Casts rays from the label centre until the vinyl ends. Neighbouring records
    shorten some rays (their labels are bright) and lengthen others (their vinyl
    merges with ours), so neither the median nor an extreme is reliable; the true
    edge is the *mode* of ray lengths, since every unobstructed direction agrees
    on it. Rays leaving the image are censored. None when too few rays survive.
    """
    height, width = mask.shape
    start = label.radius * 1.05
    limit = label.radius * 4.5  # a 12" disc is ~3x its label radius
    lengths: list[float] = []
    for phi in np.linspace(0, 2 * np.pi, n_rays, endpoint=False):
        dx, dy = np.cos(phi), np.sin(phi)
        t = start
        while t < limit:
            x, y = int(round(label.cx + t * dx)), int(round(label.cy + t * dy))
            if not (0 <= x < width and 0 <= y < height):
                break  # censored
            if mask[y, x] == 0:
                lengths.append(t)
                break
            t += 1.0
    if len(lengths) < n_rays / 4:
        return None
    arr = np.asarray(lengths)
    bin_width = max(1.0, 0.06 * label.radius)
    bins = np.arange(start, limit + bin_width, bin_width)
    counts, edges = np.histogram(arr, bins=bins)
    best = int(np.argmax(counts))
    lo, hi = edges[max(best - 1, 0)], edges[min(best + 2, len(edges) - 1)]
    chosen = arr[(arr >= lo) & (arr < hi)]
    return float(np.median(chosen)) if len(chosen) else None


def _kind(label_r: float, disc_r: float | None, threshold: float) -> DetectionKind:
    if disc_r is None:
        return DetectionKind.LABEL_7  # the primary use case; nothing better to go on
    return DetectionKind.LABEL_7 if label_r / disc_r > threshold else DetectionKind.LABEL_12


def _scaled(e: Ellipse, factor: float) -> Ellipse:
    return Ellipse(
        e.cx * factor, e.cy * factor, (e.axes[0] * factor, e.axes[1] * factor), e.angle_deg
    )


def _dedupe(found):
    """Drop a candidate whose centre lies inside a more confident one."""
    kept: list[tuple[Ellipse, float, float | None]] = []
    for item in sorted(found, key=lambda f: -f[1]):
        e = item[0]
        if any(np.hypot(e.cx - k.cx, e.cy - k.cy) < k.radius for k, _, _ in kept):
            continue
        kept.append(item)
    return kept


def _reading_order(detections: list[Detection]) -> list[Detection]:
    if not detections:
        return detections
    row_height = 2 * float(np.median([d.ellipse.radius for d in detections]))
    return sorted(detections, key=lambda d: (round(d.ellipse.cy / row_height), d.ellipse.cx))
