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

## Discogs endpoints: verified against reference clients, not the official docs

`discogs.com/developers` was unreachable from here, so the §6.6 paths were checked
against the source of clients that are used in production:

- [python3-discogs-client](https://github.com/joalla/discogs_client) (`client.py`,
  `models.py`, `fetchers.py`, `utils.py`): OAuth URLs, search, releases, collection
  folders/instances, wantlist, rate-limit headers, 429 backoff.
- [disconnect](https://github.com/bartve/disconnect) (Node; `lib/collection.js`,
  `lib/wantlist.js`, `lib/client.js`): collection and wantlist paths, auth header
  formats, the 25/60-per-minute queue.
- [go-discogs](https://github.com/irlndts/go-discogs), the
  [php-discogs-api](https://packagist.org/packages/calliostro/php-discogs-api) method
  list, an [OpenAPI description](https://repo.rock-n-code.com/rock-n-code/discogs-service)
  and two Discogs MCP servers: corroborate the custom-fields endpoints.

| Endpoint | Status |
|---|---|
| `POST /oauth/request_token`, `GET www.discogs.com/oauth/authorize?oauth_token=`, `POST /oauth/access_token`, `GET /oauth/identity` | verified (python client) |
| `GET /database/search` (`q`, `catno`, `label`, `barcode`, `artist`, `release_title`, `track`, `format`, `type`, `page`, `per_page`) | verified |
| `GET /releases/{id}` | verified |
| `GET /users/{u}/collection/folders` | verified |
| `GET /users/{u}/collection/folders/{fid}/releases` (paginated, folder 0 = all, 1 = Uncategorized) | verified |
| `GET /users/{u}/collection/releases/{rid}` (instances of one release) | verified |
| `POST /users/{u}/collection/folders/{fid}/releases/{rid}` → `{instance_id, resource_url}` | path verified; response shape from memory |
| `POST .../releases/{rid}/instances/{iid}` body `{rating, folder_id}` (rate / move) | verified |
| `DELETE .../releases/{rid}/instances/{iid}` | verified |
| `GET /users/{u}/collection/fields` | path corroborated (OpenAPI, PHP, MCP); not in the Python/Node clients |
| `POST .../instances/{iid}/fields/{field_id}` body `{"value": ...}` | path corroborated; **body key from memory** |
| `GET /users/{u}/wants`, `PUT /users/{u}/wants/{rid}` body `{notes, rating}`, `DELETE /users/{u}/wants/{rid}` | verified |

Other facts confirmed: user tokens go as `Authorization: Discogs token=...` (Node) or
`?token=` (Python); app credentials as `Authorization: Discogs key=..., secret=...`;
the Python client backs off on 429 only, exponentially with jitter, and does not read
`Retry-After`; header names are `X-Discogs-Ratelimit`, `-Used`, `-Remaining`.
None of the clients implement anything about a per-user cap on custom fields, so
that open question stays open.

`src/vinyl/discogs/client.py` implements all of the above; `tests/fake_discogs.py`
is an in-memory server with these shapes. The first run against the real API must
re-check the two "from memory" items and every response shape in the fake.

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

## Hardware: 24 GB MacBook Pro first, 36 GB Studio later

The spec sized everything for the Studio. Development may start on a 24 GB laptop.
Nothing in the code changes: the default model (Qwen2.5-VL 7B 4-bit, ~6 GB) fits
both, and the machine only shows up in `VINYL_VLM_MODEL` and in Docker Desktop's
memory limit. What changes is the benchmark: 32B 4-bit (~18 GB) does not fit in 24 GB
next to macOS and Docker, so on the laptop the §7.3 comparison is 3B vs 7B 4-bit vs
7B 8-bit, and the 7B-vs-32B question waits for the Studio. The golden set and the
scoring are the same either way, so the laptop run still sets the regression
baseline. Budget table in `host/mlx/README.md`.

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
- A real Discogs run. The client and matcher exist and are tested against the fake;
  nothing has talked to api.discogs.com yet.
- TLS. The PWA camera needs HTTPS (§7.4); Compose binds the API to loopback and
  expects Caddy or Tailscale in front. Decide before phone testing.

## OAuth library

`authlib` signs OAuth 1.0a requests (HMAC-SHA1) and runs the three-step dance. Its
httpx integration prints a deprecation warning in 1.9 (it wants `httpx2`); the
alternative is ~60 lines of hand-rolled RFC 5849 signing, which is easy to get
subtly wrong. Revisit when the httpx2 migration settles.

## Dependency versions

`uv sync` resolved OpenCV 5.0 and SQLAlchemy 2.1, both newer than the code was
written against. All tests pass on them; pin `<5`/`<2.1` only if something breaks.

## Still open (from HANDOFF.md §10)

Tombstone rule (default stays "surface, never auto-delete"), tags → one custom
field per tag vs one comma-joined field (check the per-user cap), retention of
original uploads.
