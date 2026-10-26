import cv2
import numpy as np

from vinyl.pipeline.rectify import ellipse_to_circle_homography, rectify, to_crop, to_original
from vinyl.pipeline.types import Ellipse


def _ellipse_image(e: Ellipse, size=(900, 700)):
    img = np.zeros((size[1], size[0], 3), np.uint8)
    cv2.ellipse(
        img,
        (int(e.cx), int(e.cy)),
        (int(e.axes[0] / 2), int(e.axes[1] / 2)),
        e.angle_deg,
        0,
        360,
        (255, 255, 255),
        -1,
    )
    return img


def test_ellipse_becomes_centred_circle_of_known_radius():
    e = Ellipse(430.0, 310.0, (260.0, 170.0), 37.0)
    crop, h = rectify(_ellipse_image(e), e, size=640, margin=1.08)
    mask = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) > 127
    contours, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    (cx, cy), (a, b), _ = cv2.fitEllipse(max(contours, key=cv2.contourArea))
    assert abs(cx - 320) < 2 and abs(cy - 320) < 2
    assert abs(a / b - 1) < 0.03, (a, b)
    assert abs(max(a, b) / 2 - 320 / 1.08) < 3


def test_homography_round_trips_points():
    e = Ellipse(100.0, 200.0, (80.0, 50.0), 120.0)
    h = ellipse_to_circle_homography(e, 640)
    pts = np.array([[100.0, 200.0], [140.0, 200.0], [60.0, 230.0]])
    assert np.allclose(to_original(h, to_crop(h, pts)), pts)
    assert np.allclose(to_crop(h, pts[:1]), [[320.0, 320.0]])


def test_small_label_is_upsampled_without_error():
    e = Ellipse(50.0, 50.0, (30.0, 28.0), 0.0)
    img = np.zeros((100, 100, 3), np.uint8)
    crop, _ = rectify(img, e)
    assert crop.shape == (640, 640, 3)
