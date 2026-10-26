# Decisions and findings — session one (2026-10-26)

Things decided or learned while building the skeleton. Each entry says what was
decided, why, and what would change it. HANDOFF.md is the spec; this is the diff.

## Where the code lives

HANDOFF.md says "drop this at the repo root", but `lilaland/me` is the portfolio
site (Vite + GitHub Pages at the root). The project is namespaced under `vinyl/`
so the two do not collide (two `package.json`/`README.md`/deploy stories). Moving
it to its own repository later is `git subtree split -P vinyl`.

## Discogs CORS probe: not run yet

The `curl` from HANDOFF.md §4 could not run in this session: outbound access to
`api.discogs.com` is denied by the cloud environment's network policy (the proxy
answered 403 to CONNECT). It must be run from the Mac. It only affects the
*future native app*; the PWA goes through the server regardless, because the
rate limiter has to be global (per source IP) and the OAuth secrets must not
reach the browser.

## Discogs endpoints: still from memory

`discogs.com/developers` was equally unreachable from here. What could be
corroborated from third-party client documentation (python3-discogs-client,
minim, go-discogs): folder `0` is "all", folder `1` is "Uncategorized", collection
items are *instances* and remove/move operate on instances, and the rate-limit
figures and header names in §4 (60/25 per minute by IP, moving 60 s window,
`X-Discogs-Ratelimit*`). The exact paths in §6.6 remain unverified; verify them
against the official reference at the start of phase 3, before writing the push
path.

## VLM server API (verified from the mlx-vlm README)

`mlx_vlm.server --host 127.0.0.1 --port 8080 --model <repo>` exposes an
OpenAI-compatible `POST /v1/chat/completions` that accepts `response_format`
with a JSON schema and images as `data:` URLs, plus `GET /health` returning
`{"status":"healthy","loaded_model":...}`. Its `--host` defaults to `0.0.0.0`, so
the launchd script passes `127.0.0.1` explicitly. Ollama's native `POST /api/chat`
takes base64 `images` and a JSON schema in `format` (verified from its API docs).
Both are implemented in `src/vinyl/pipeline/transcribe.py`; a hosted
OpenAI-compatible endpoint is the same class with a bearer token.

Model identifiers: the README names `mlx-community/Qwen2.5-VL-3B-Instruct-4bit`
and `...-32B-Instruct-8bit`. The 7B 4-bit and 32B 4-bit repos are assumed to exist
on the `mlx-community` hub; check on first pull.

## Segmentation: holes in the dark mask, fitted on the visible arc

§6.1 suggests thresholding on saturation and value. A label is instead found as a
*hole* in the vinyl-dark mask (V < 70): this finds white and grey labels, which a
saturation threshold does not, and ignores a coloured rug. Records cut by the frame
are recovered by padding the mask with a dark border.

Overlap matters: loose 45s cover each other, and the covering record's vinyl takes
a bite out of the lower one's label hole. Fitting the ellipse to the hull and then
refitting on the outline points that lie on it drops the bite, so the centre and
radius come from the visible arc. Shape is judged by *arc support* (share of the
outline on the ellipse) and *arc coverage* (angular span), not by area IoU, which
fails on any occlusion. Rug gaps between records have concave outlines and fail
support. 7"/12" is decided by label radius / disc radius (≈0.5 vs ≈0.33, threshold
0.42) with the disc radius taken as the *mode* of ray lengths from the label centre,
because neighbours both shorten and lengthen rays.

Measured on synthetic rug photos (`tests/synth.py`, 50 records, five seeds each),
recall by centre separation in units of disc radius: see the table in README.md
"Status". Real-photo recall is what the harness in `bench/` measures; the synthetic
numbers only show the geometry code behaves.

Not handled in v1: coloured or clear vinyl (no dark ring), sleeves (phase 5).

## Database

- One driver: psycopg 3 serves the async app (`postgresql+psycopg://`) and the
  synchronous Alembic runs. Fewer moving parts than asyncpg + psycopg2.
- `pgvector/pgvector:pg16` is the Compose image, but `CREATE EXTENSION vector` is
  deferred to the migration that first needs it (CLIP re-rank table, phase 1).
  Nothing dangling, and tests run on a plain Postgres.
- `record_fields`/`track_fields` have a surrogate id plus an index on
  (record_id, field_name), as specified, and deliberately *no* uniqueness on
  (record, field, provenance): a re-run with a newer model adds a second OBSERVED
  row with a different `source_ref`.
- Enum values are stored as the lowercase strings (`values_callable`), so
  `Provenance.OBSERVED` is `"observed"` in the database too.
- Postgres enum types are not dropped by `drop_table`; the initial migration's
  downgrade drops them explicitly (the migration test checks this).

## Not added yet, on purpose

- The job queue (arq + Redis). It enters in phase 1 together with the first
  upload → pipeline job; a Redis service nothing uses is dead configuration.
- Any Discogs client code. Phase 1 (`Matcher` implementation) needs the CORS probe
  and the endpoint verification above first.
- TLS. The PWA camera needs HTTPS (§7.4); Compose binds the API to loopback and
  expects Caddy or Tailscale in front. Decide before phone testing.

## Dependency versions

`uv sync` resolved OpenCV 5.0 and SQLAlchemy 2.1, both newer than the code was
written against. All tests pass on them; pin `<5`/`<2.1` only if something breaks.

## Still open (from HANDOFF.md §10)

Tombstone rule (default stays "surface, never auto-delete"), tags → one custom
field per tag vs one comma-joined field (check the per-user cap), retention of
original uploads.
