import json

import pytest

from mark_records import Marker
from score import load_truth, normalize, outcome, regressions, render, score
from vinyl.pipeline.types import TRANSCRIPTION_FIELDS


def test_normalize_codes_and_text():
    assert normalize("catalog_number", " sta-0033 ") == "STA0033"
    assert normalize("catalog_number", "STA 0033") == "STA0033"
    assert normalize("barcode", "0 12345 67890 1") == "0123456789 01".replace(" ", "")
    assert normalize("artist", "Johnnie  Taylor") == "johnnie taylor"
    assert normalize("title_a", "Who's Making Love") == "who s making love"
    assert normalize("publisher", "East/Memphis Music & BMI") == "east memphis music and bmi"
    assert normalize("artist", "   ") is None
    assert normalize("artist", None) is None


@pytest.mark.parametrize(
    "truth,pred,expected",
    [
        (None, None, "correct_null"),
        (None, "Barry White", "hallucination"),
        ("STA-0033", None, "missed"),
        ("STA-0033", "sta 0033", "correct"),
        ("STA-0033", "STA-0038", "wrong"),
        ("", "", "correct_null"),
    ],
)
def test_outcomes(truth, pred, expected):
    assert outcome("catalog_number", truth, pred) == expected


def _truth_rows():
    base = dict.fromkeys(TRANSCRIPTION_FIELDS)
    return [
        {
            "crop": "a.png",
            "verified": True,
            "fields": {**base, "label_name": "Stax", "catalog_number": "STA-0033"},
        },
        {
            "crop": "b.png",
            "verified": True,
            "fields": {**base, "label_name": "Hi", "artist": "Al Green"},
        },
        {"crop": "c.png", "verified": False, "fields": {**base, "label_name": "Sussex"}},
    ]


def _pred(crop, **values):
    fields = {name: {"value": None, "confidence": 0.0} for name in TRANSCRIPTION_FIELDS}
    for k, v in values.items():
        fields[k] = {"value": v, "confidence": 0.9}
    return {"crop": crop, "model": "m", "fields": fields, "other_text": [], "latency_ms": 1200}


def test_score_buckets_and_skips_unverified(tmp_path, capsys):
    truth_path = tmp_path / "truth.jsonl"
    truth_path.write_text("\n".join(json.dumps(r) for r in _truth_rows()))
    truth = load_truth(truth_path)
    assert set(truth) == {"a.png", "b.png"}
    preds = [
        _pred(
            "a.png", label_name="STAX", catalog_number="STA 0033", artist="Barry White"
        ),  # 1 hallucination
        _pred("b.png", label_name="Hi"),  # artist missed
        _pred("c.png", label_name="Sussex"),  # unverified: ignored
    ]
    ms = score(truth, preds, "m")
    assert ms.crops == 2 and ms.errors == 0 and ms.mean_latency_ms == 1200
    assert ms.fields["label_name"].counts == {"correct": 2}
    assert ms.fields["catalog_number"].counts == {"correct": 1, "correct_null": 1}
    assert ms.fields["artist"].counts == {"hallucination": 1, "missed": 1}
    assert ms.fields["artist"].accuracy == 0.0
    assert ms.fields["artist"].hallucination_rate == 1.0
    assert ms.fields["label_name"].confident_precision == 1.0
    assert ms.fields["title_a"].read_accuracy is None  # never present in truth
    table = render([ms])
    assert table.splitlines()[0].startswith("## m")
    assert table.splitlines()[4].startswith("| catalog_number |")  # listed first


def test_error_rows_count_as_missed():
    truth = {r["crop"]: r for r in _truth_rows() if r["verified"]}
    ms = score(truth, [{"crop": "a.png", "model": "m", "error": "timeout"}], "m")
    assert ms.errors == 1
    assert ms.fields["catalog_number"].counts == {"missed": 1}
    assert ms.fields["artist"].counts == {"correct_null": 1}


def test_regression_detection():
    truth = {r["crop"]: r for r in _truth_rows() if r["verified"]}
    ms = score(truth, [_pred("a.png"), _pred("b.png")], "m")  # all nulls
    baseline = {
        "model": "m",
        "fields": {"label_name": {"accuracy": 1.0}, "title_a": {"accuracy": 1.0}},
    }
    assert regressions(ms, baseline, 0.02) == ["m: label_name accuracy 1.000 -> 0.000"]


def test_marker_two_clicks_make_a_record():
    m = Marker("rug.jpg", default_size="7")
    m.click(100, 100)
    assert m.pending == (100, 100) and m.records == []
    m.click(130, 140)
    assert m.records == [{"id": 1, "cx": 100, "cy": 100, "r": 50.0, "size": "7"}]
    m.click(300, 300)
    m.undo()  # cancels the pending centre, keeps the record
    assert m.pending is None and len(m.records) == 1
    m.set_size("12")
    assert m.records[0]["size"] == "12"
    m.undo()
    assert m.records == []
    m.click(10, 10)
    m.click(10, 11)  # too close to be an edge: ignored
    assert m.records == [] and m.pending is None
    assert json.loads(m.to_json()) == {"photo": "rug.jpg", "records": []}
