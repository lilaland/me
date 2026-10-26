"""Warp a detected label to a fixed-size, face-on crop (HANDOFF.md §6.2).

The ellipse the camera saw is mapped to a circle. The 3x3 homography is kept so
the UI can draw results back onto the original photo, which is how the user maps
a result to a physical record on the floor. Rotation is left as-is: the VLM
handles arbitrary rotation and solving it geometrically is not worth it.
"""

from __future__ import annotations

import cv2
import numpy as np

from .types import Ellipse

CROP_SIZE = 640
MARGIN = 1.08  # keep a thin ring of vinyl around the label for context


def ellipse_to_circle_homography(
    ellipse: Ellipse, size: int = CROP_SIZE, margin: float = MARGIN
) -> np.ndarray:
    """3x3 matrix mapping original-image pixels to crop pixels.

    The ellipse lands on a circle of radius size/2/margin centred in the crop.
    """
    theta = np.deg2rad(ellipse.angle_deg)
    c, s = np.cos(theta), np.sin(theta)
    a, b = ellipse.axes[0] / 2, ellipse.axes[1] / 2
    k = (size / 2) / margin
    to_origin = np.array([[1, 0, -ellipse.cx], [0, 1, -ellipse.cy], [0, 0, 1]], float)
    unrotate = np.array([[c, s, 0], [-s, c, 0], [0, 0, 1]], float)
    to_unit = np.array([[1 / a, 0, 0], [0, 1 / b, 0], [0, 0, 1]], float)
    to_crop = np.array([[k, 0, size / 2], [0, k, size / 2], [0, 0, 1]], float)
    return to_crop @ to_unit @ unrotate @ to_origin


def rectify(
    image_bgr: np.ndarray, ellipse: Ellipse, size: int = CROP_SIZE, margin: float = MARGIN
) -> tuple[np.ndarray, np.ndarray]:
    """Return (crop, homography). Always warps from the full-resolution original."""
    h = ellipse_to_circle_homography(ellipse, size, margin)
    upsampling = ellipse.radius < (size / 2) / margin
    interp = cv2.INTER_CUBIC if upsampling else cv2.INTER_LINEAR
    crop = cv2.warpPerspective(image_bgr, h, (size, size), flags=interp)
    return crop, h


def to_original(homography: np.ndarray, crop_points: np.ndarray) -> np.ndarray:
    """Map (N, 2) crop pixel coordinates back onto the original image."""
    pts = np.asarray(crop_points, np.float64).reshape(-1, 1, 2)
    return cv2.perspectiveTransform(pts, np.linalg.inv(homography)).reshape(-1, 2)


def to_crop(homography: np.ndarray, original_points: np.ndarray) -> np.ndarray:
    """Map (N, 2) original image coordinates into the crop."""
    pts = np.asarray(original_points, np.float64).reshape(-1, 1, 2)
    return cv2.perspectiveTransform(pts, homography).reshape(-1, 2)
