# Benchmark harness

Everything else in this project is measured against what this directory produces
(HANDOFF.md §11: "Steps 2–4 produce the regression suite everything else is built
against. They are not setup work.").

## 1. Mark the records (on the Mac, needs a window)

```bash
uv run bench/mark_records.py ~/Pictures/rug1.jpg --out bench/golden/annotations/rug1.json --size 7
uv run bench/mark_records.py ~/Pictures/rug2.jpg --out bench/golden/annotations/rug2.json --size 7
```

Two clicks per record: the label centre, then a point on the label's edge. `u` undoes,
`7`/`1` set the last record's size, `s` saves, `q` saves and quits. Mark every record,
including partly covered ones; the recall number is only honest if the denominator is.

## 2. Measure segmentation recall

```bash
uv run bench/segmentation_recall.py bench/golden/annotations/*.json --overlay /tmp/overlays
```

Prints recall, precision and 7"/12" accuracy per photo. The overlay images show
found (green), missed (red) and false positives (yellow); look at the misses before
touching `SegmentParams`.

## 3. Cut the golden crops and fill in the ground truth

```bash
uv run bench/build_golden.py bench/golden/annotations/*.json
```

Writes `golden/crops/<photo>_<id>.png` and appends a skeleton row per crop to
`golden/ground_truth.jsonl`. Open each crop and type exactly what is printed into the
row's `fields`; leave `null` for anything not visible; set `"verified": true`. The
scorer ignores unverified rows. **Never fill the truth from a model's output.**

Aim for 50 crops covering both photos, a few white labels, a few 12" if you have them,
and the worst-lit ones. Commit the crops (~100 KB each) and the truth file.

## 4. Transcribe with each candidate model

Start the server with one model at a time (see `host/mlx/README.md`). On the 24 GB
MacBook Pro the comparison is 3B 4-bit vs 7B 4-bit vs 7B 8-bit (32B does not fit);
on the 36 GB Studio add 32B 4-bit. Then:

```bash
uv run bench/transcribe_golden.py --model mlx-community/Qwen2.5-VL-7B-Instruct-4bit \
    --out bench/golden/predictions/qwen2.5-vl-7b-4bit.jsonl
# restart the server with the 32B model, then
uv run bench/transcribe_golden.py --model mlx-community/Qwen2.5-VL-32B-Instruct-4bit \
    --out bench/golden/predictions/qwen2.5-vl-32b-4bit.jsonl
```

Runs are resumable; delete the output file to start over. Use `--backend ollama` or
`--backend hosted --base-url ... ` with `VINYL_VLM_API_KEY` to compare other backends.

## 5. Score

```bash
uv run bench/score.py bench/golden/predictions/*.jsonl --json bench/golden/results.json
```

Per field: accuracy, read accuracy, hallucination rate, precision of confident reads,
and the five raw buckets. Catalog number is listed first because it decides whether
matching is near-deterministic. Commit `results.json` as the baseline; later runs with
`--baseline bench/golden/results.json` exit non-zero on a regression.

What to look at when choosing the model: catalog-number read accuracy first,
hallucination rate second (a model that invents artists is worse than one that says
null), latency third.
