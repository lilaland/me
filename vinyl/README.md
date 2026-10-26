# Vinyl catalog

Self-hosted vinyl catalog: photograph records (one or fifty), find each label,
transcribe what is printed on it with a local vision model, match against Discogs,
confirm, sync. `HANDOFF.md` is the spec; `docs/DECISIONS.md` is what changed or was
learned while building.

The one rule that shapes everything: every field carries its **provenance**
(`observed` / `matched` / `external` / `user` / `inferred`), the model is only ever
asked to *transcribe*, never to identify, and only `matched` data is pushed to
Discogs. See `src/vinyl/provenance.py`.

## Layout

```
src/vinyl/            FastAPI app (/health), settings, SQLAlchemy models
src/vinyl/pipeline/   segment -> rectify -> transcribe -> match
src/vinyl/discogs/    API client: global rate limiter, OAuth 1.0a, collection + wantlist
alembic/              migrations (0001: the §5 schema)
bench/                golden set + benchmark harness; see bench/README.md
host/mlx/             the native MLX-VLM service for the Mac (launchd)
tests/                pytest; synthetic rug photos with exact ground truth
docker-compose.yml    Postgres (pgvector image) + API; VLM reached on the host
```

## Run (Mac Studio)

```bash
brew install uv docker            # Docker Desktop
cd vinyl && make dev && make test
cp .env.example .env              # set POSTGRES_PASSWORD and VINYL_TOKEN_ENCRYPTION_KEY
host/mlx/install_launchd.sh       # native VLM server on 127.0.0.1:8080 (downloads the model)
                                  # 24 GB machine: cap Docker Desktop memory (~3 GB); see host/mlx/README.md
make up                           # Postgres + API, migrations applied on start
curl -s localhost:8000/health     # {"status":"ok","db":"ok","vlm":{"status":"ok","model":...}}
```

Develop without Docker: run Postgres however you like, set `VINYL_DATABASE_URL`,
`uv run alembic upgrade head`, `uv run uvicorn vinyl.app:app --reload`.

Tests that need a database are skipped unless `VINYL_TEST_DATABASE_URL` is set (CI
sets it; `.github/workflows/vinyl.yml`).

## Status after session one

Done (HANDOFF.md §11 step 1 and the harness for steps 2–4):

- repo skeleton, Compose, Postgres schema + migration, `/health`, launchd service
- segmentation (`find_labels`) and rectification with the homography kept
- transcriber with MLX / Ollama / hosted backends behind one Protocol, strict JSON
- `bench/`: marking tool, golden-set builder, transcription runner, scorer with
  hallucination rate and regression gating, segmentation recall with overlays
- Discogs client (search, release, OAuth dance, collection instances, custom fields,
  wantlist) with one process-wide rate limiter, and the `DiscogsMatcher`
  (catalog number → barcode → artist/title fallbacks), both tested against an
  in-memory fake Discogs (`tests/fake_discogs.py`)

Not done, needs the Mac and the two rug photos (see `bench/README.md`):

1. mark the ~66 records in the two photos (`bench/mark_records.py`)
2. `bench/segmentation_recall.py` on them; fix misses before anything else
3. `bench/build_golden.py`, then hand-fill `ground_truth.jsonl` for ~50 crops
4. benchmark Qwen2.5-VL 7B vs 32B (4-bit) with `bench/transcribe_golden.py` +
   `bench/score.py`; commit `results.json` as the baseline
5. run the Discogs CORS probe from HANDOFF.md §4, and run `tests/fake_discogs.py`'s
   shapes against the real API (see docs/DECISIONS.md for the two items still from memory)

Segmentation on synthetic rug photos (50 records, five seeds; separation is the
minimum centre distance in disc radii, so 1.15 means neighbours cover up to a
third of a label's outline):

| separation | records | recall (min–mean) | precision (min) | 7"/12" accuracy |
|---|---:|---:|---:|---:|
| 1.10 | 50 | 0.92 – 0.96 | 0.98 | 1.00 |
| 1.15 | 50 | 0.92 – 0.97 | 0.98 | 1.00 |
| 1.30 | 49 | 0.98 – 0.99 | 0.98 | 1.00 |
| 1.50 | 37 | 1.00 – 1.00 | 1.00 | 1.00 |
| 1.70 | 30 | 0.97 – 0.99 | 1.00 | 1.00 |

Misses at high density are labels bitten by two neighbours at once (under half the
outline visible). Real-photo numbers come from `bench/segmentation_recall.py`.
