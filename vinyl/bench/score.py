"""Score transcription predictions against the hand-verified golden set.

    uv run bench/score.py bench/golden/predictions/*.jsonl [--truth bench/golden/ground_truth.jsonl]
                          [--json results.json] [--baseline results.json --tolerance 0.02]

For each field and each model, prediction vs truth lands in one of five buckets:

    correct        both have text and it matches after normalisation
    wrong          both have text and it does not match
    missed         truth has text, the model said null
    hallucination  truth is null (not printed), the model produced text  <- the failure in §1
    correct_null   both null

`accuracy` counts correct + correct_null over all crops. `read_acc` is correct over
crops where the text exists. `halluc` is hallucination over crops where it does not.
Catalog number is the field that matters most (HANDOFF.md §6.3); it is listed first.

With --baseline, exits 1 if any field's accuracy fell by more than --tolerance,
which is how this doubles as the regression suite.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from vinyl.pipeline.types import TRANSCRIPTION_FIELDS

DEFAULT_TRUTH = Path(__file__).parent / "golden" / "ground_truth.jsonl"
CODE_FIELDS = {"catalog_number", "barcode", "matrix_visible"}
OUTCOMES = ("correct", "wrong", "missed", "hallucination", "correct_null")

_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)
_SPACES = re.compile(r"\s+")


def normalize(name: str, value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    if name in CODE_FIELDS:
        return re.sub(r"[^0-9A-Za-z]", "", value).upper() or None
    value = value.replace("&", " and ")
    value = _PUNCT.sub(" ", value.casefold())
    return _SPACES.sub(" ", value).strip() or None


def outcome(name: str, truth: str | None, pred: str | None) -> str:
    t, p = normalize(name, truth), normalize(name, pred)
    if t is None and p is None:
        return "correct_null"
    if t is None:
        return "hallucination"
    if p is None:
        return "missed"
    return "correct" if t == p else "wrong"


@dataclass
class FieldScore:
    counts: Counter = field(default_factory=Counter)
    confident_right: int = 0  # correct with confidence >= 0.8
    confident_total: int = 0

    @property
    def n(self) -> int:
        return sum(self.counts.values())

    @property
    def accuracy(self) -> float:
        return (self.counts["correct"] + self.counts["correct_null"]) / self.n if self.n else 0.0

    @property
    def read_accuracy(self) -> float | None:
        present = self.counts["correct"] + self.counts["wrong"] + self.counts["missed"]
        return self.counts["correct"] / present if present else None

    @property
    def hallucination_rate(self) -> float | None:
        absent = self.counts["hallucination"] + self.counts["correct_null"]
        return self.counts["hallucination"] / absent if absent else None

    @property
    def confident_precision(self) -> float | None:
        return self.confident_right / self.confident_total if self.confident_total else None


@dataclass
class ModelScore:
    model: str
    fields: dict[str, FieldScore] = field(default_factory=lambda: defaultdict(FieldScore))
    crops: int = 0
    errors: int = 0
    latencies_ms: list[int] = field(default_factory=list)

    @property
    def mean_latency_ms(self) -> float | None:
        return sum(self.latencies_ms) / len(self.latencies_ms) if self.latencies_ms else None

    def to_dict(self) -> dict:
        return {
            "model": self.model,
            "crops": self.crops,
            "errors": self.errors,
            "mean_latency_ms": self.mean_latency_ms,
            "fields": {
                name: {
                    "accuracy": fs.accuracy,
                    "read_accuracy": fs.read_accuracy,
                    "hallucination_rate": fs.hallucination_rate,
                    "confident_precision": fs.confident_precision,
                    **dict(fs.counts),
                }
                for name, fs in self.fields.items()
            },
        }


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def load_truth(path: Path) -> dict[str, dict]:
    rows = load_jsonl(path)
    verified = {r["crop"]: r for r in rows if r.get("verified")}
    skipped = len(rows) - len(verified)
    if skipped:
        print(
            f"note: {skipped} ground-truth rows are not verified and were skipped", file=sys.stderr
        )
    return verified


def score(truth: dict[str, dict], predictions: list[dict], model: str) -> ModelScore:
    ms = ModelScore(model)
    for pred in predictions:
        row = truth.get(pred["crop"])
        if row is None:
            continue  # no verified truth for this crop
        ms.crops += 1
        if pred.get("error"):
            ms.errors += 1
            for name in TRANSCRIPTION_FIELDS:  # an error reads as "missed" for every present field
                ms.fields[name].counts[outcome(name, row["fields"].get(name), None)] += 1
            continue
        if pred.get("latency_ms") is not None:
            ms.latencies_ms.append(int(pred["latency_ms"]))
        for name in TRANSCRIPTION_FIELDS:
            got = pred["fields"].get(name) or {}
            result = outcome(name, row["fields"].get(name), got.get("value"))
            fs = ms.fields[name]
            fs.counts[result] += 1
            if got.get("value") is not None and float(got.get("confidence", 0)) >= 0.8:
                fs.confident_total += 1
                fs.confident_right += result == "correct"
    return ms


def _fmt(x: float | None) -> str:
    return "   -  " if x is None else f"{x:6.3f}"


def render(scores: list[ModelScore]) -> str:
    fields = ("catalog_number", *(f for f in TRANSCRIPTION_FIELDS if f != "catalog_number"))
    lines = []
    for ms in scores:
        lat = "n/a" if ms.mean_latency_ms is None else f"{ms.mean_latency_ms:.0f} ms"
        lines.append(f"## {ms.model}  ({ms.crops} crops, {ms.errors} errors, mean latency {lat})")
        lines.append("")
        lines.append(
            "| field | accuracy | read_acc | halluc | conf≥0.8 prec "
            "| correct | wrong | missed | halluc | null ok |"
        )
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
        for name in fields:
            fs = ms.fields[name]
            c = fs.counts
            lines.append(
                f"| {name} | {_fmt(fs.accuracy)} | {_fmt(fs.read_accuracy)} |"
                f" {_fmt(fs.hallucination_rate)} | {_fmt(fs.confident_precision)} |"
                f" {c['correct']} | {c['wrong']} | {c['missed']} |"
                f" {c['hallucination']} | {c['correct_null']} |"
            )
        lines.append("")
    if len(scores) > 1:
        lines.append("## Side by side (accuracy)")
        lines.append("")
        lines.append("| field | " + " | ".join(ms.model for ms in scores) + " |")
        lines.append("|---|" + "---:|" * len(scores))
        for name in fields:
            lines.append(
                f"| {name} | " + " | ".join(_fmt(ms.fields[name].accuracy) for ms in scores) + " |"
            )
        lines.append("")
    return "\n".join(lines)


def regressions(current: ModelScore, baseline: dict, tolerance: float) -> list[str]:
    out = []
    for name, stats in baseline.get("fields", {}).items():
        before, now = stats.get("accuracy"), current.fields[name].accuracy
        if before is not None and now < before - tolerance:
            out.append(f"{current.model}: {name} accuracy {before:.3f} -> {now:.3f}")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("predictions", nargs="+", type=Path)
    parser.add_argument("--truth", type=Path, default=DEFAULT_TRUTH)
    parser.add_argument("--json", type=Path, help="write per-model results here")
    parser.add_argument("--baseline", type=Path, help="results.json from an earlier run")
    parser.add_argument("--tolerance", type=float, default=0.02)
    args = parser.parse_args(argv)

    truth = load_truth(args.truth)
    if not truth:
        print(f"no verified ground truth in {args.truth}", file=sys.stderr)
        return 1
    scores = []
    for path in args.predictions:
        preds = load_jsonl(path)
        model = next((p.get("model") for p in preds if p.get("model")), path.stem)
        scores.append(score(truth, preds, model))
    print(render(scores))
    if args.json:
        args.json.write_text(json.dumps([s.to_dict() for s in scores], indent=2))
    if args.baseline:
        base = json.loads(args.baseline.read_text())
        by_model = {b["model"]: b for b in (base if isinstance(base, list) else [base])}
        failures = [
            r
            for s in scores
            if s.model in by_model
            for r in regressions(s, by_model[s.model], args.tolerance)
        ]
        if failures:
            print("REGRESSIONS:\n  " + "\n  ".join(failures), file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
