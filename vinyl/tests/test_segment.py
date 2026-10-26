import cv2
import numpy as np

from segmentation_recall import Marked, match_detections
from synth import make_rug_photo
from vinyl.pipeline.segment import find_labels
from vinyl.pipeline.types import DetectionKind


def _marked(truth):
    return [
        Marked(i, t.cx, t.cy, t.label_r, "7" if t.is_seven else "12") for i, t in enumerate(truth)
    ]


def test_finds_labels_on_a_densely_packed_rug_photo():
    """Centres 1.15 disc radii apart: neighbours cover up to a third of a label's outline."""
    img, truth = make_rug_photo(n_records=50, seed=1, min_separation=1.15)
    result = match_detections(_marked(truth), find_labels(img))
    assert len(truth) >= 40, "placement failed to fit enough records"
    assert result.recall >= 0.9, (result.recall, [m.id for m in result.missed])
    assert result.precision >= 0.95, (result.precision, len(result.false_positives))
    assert result.size_accuracy is not None and result.size_accuracy >= 0.9


def test_finds_labels_with_moderate_overlap():
    img, truth = make_rug_photo(n_records=50, seed=1, min_separation=1.3)
    result = match_detections(_marked(truth), find_labels(img))
    assert result.recall >= 0.95, (result.recall, [m.id for m in result.missed])
    assert result.precision >= 0.95


def test_recall_holds_across_seeds():
    recalls = []
    for seed in range(2, 6):
        img, truth = make_rug_photo(n_records=30, size=(1200, 900), seed=seed, min_separation=1.3)
        result = match_detections(_marked(truth), find_labels(img))
        recalls.append(result.recall)
        assert result.precision >= 0.95, (seed, len(result.false_positives))
    assert min(recalls) >= 0.9, recalls


def test_detection_geometry_matches_truth():
    img, truth = make_rug_photo(n_records=12, size=(1200, 900), seed=7, perspective=0.0)
    result = match_detections(_marked(truth), find_labels(img))
    for m, det in result.matched:
        assert abs(det.ellipse.radius - m.r) / m.r < 0.08
        assert det.disc_radius is not None
        expected_disc = m.r / (0.52 if m.size == "7" else 0.33)
        assert abs(det.disc_radius - expected_disc) / expected_disc < 0.12


def test_record_cut_off_by_the_image_edge_is_still_found():
    img, truth = make_rug_photo(
        n_records=1, size=(800, 600), seed=3, perspective=0.0, highlight=False
    )
    # move the only record so its vinyl (not its label) runs off the left edge
    t = truth[0]
    shift = int(t.cx - t.disc_r * 0.7)
    img = np.roll(img, -shift, axis=1)
    dets = find_labels(img)
    assert len(dets) == 1
    assert abs(dets[0].ellipse.cx - (t.cx - shift)) < t.label_r * 0.3


def test_plain_rug_has_no_detections():
    import random

    from synth import rug

    img = rug(600, 800, random.Random(0))
    assert find_labels(img) == []


def test_downscaled_geometry_is_reported_in_original_pixels():
    img, truth = make_rug_photo(n_records=8, size=(3200, 2400), seed=11, perspective=0.0)
    dets = find_labels(img)
    assert dets, "nothing found on the large image"
    result = match_detections(_marked(truth), dets)
    assert result.recall >= 0.85
    assert all(d.ellipse.radius > 40 for d in dets)  # labels are ~150px here, not ~75px
    assert all(d.kind in (DetectionKind.LABEL_7, DetectionKind.LABEL_12) for d in dets)


def test_white_label_is_found():
    """White labels are the case a saturation-only approach misses."""
    img = np.full((600, 800, 3), (120, 150, 190), np.uint8)
    cv2.circle(img, (400, 300), 150, (30, 28, 32), -1)
    cv2.circle(img, (400, 300), 78, (245, 245, 240), -1)
    dets = find_labels(img)
    assert len(dets) == 1
    assert abs(dets[0].ellipse.radius - 78) < 5
    assert dets[0].kind is DetectionKind.LABEL_7
