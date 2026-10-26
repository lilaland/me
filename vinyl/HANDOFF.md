# Vinyl Catalog + Discogs Sync — Build Handoff

Spec for a coding session. Written 2026-10-20. Drop this at the repo root.

---

## 1. What this is

A self-hosted vinyl catalog for a handful of users. Point a phone at records, identify them,
enrich them, tag them, and sync to Discogs collection and wantlist.

Scanning must handle:

- 7" and 12"
- the sleeve/cover, or the record label only
- one record per photo, or many (the originating use case was a photo of ~50 loose 45s on a rug)

### Origin of this spec

The approach was validated by hand on two photos of ~66 loose 45s. The manual process was:
crop each label, upscale, read the visible text, use the record label (Stax, Hi, Sussex, T-Neck)
as a genre/era prior, then match against knowledge.

**The most important finding from that exercise is a negative one.** The manual pass produced
confident-looking table rows where several artist names were pattern-matched guesses from a label
and a vibe ("Barry White?", "Erroll Garner?"), presented in the same columns as text actually read
off the label. Guesses and reads were visually indistinguishable.

The system must make that failure structurally impossible. See §5, provenance.

---

## 2. Confirmed decisions

| Question | Decision |
|---|---|
| Vision model host | Mac Studio, 36GB unified memory. Local model. |
| Audio capture / fingerprinting | **Out of scope.** BPM via third-party API lookup + manual entry, both marked unverified. |
| Client | PWA now, native iOS/Android later. Keep the API client-agnostic. |
| Discogs sync direction | **Two-way.** |

## 3. Assumptions made where no decision was given

Correct any of these before building; each one has real downstream cost.

1. **Scale:** ≤10 users, libraries in the low thousands of records, peak a few hundred scans/day.
   Postgres on one box, no sharding, no read replicas.
2. **Auth:** simple local accounts (email + password, Argon2). No SSO, no public signup.
   Discogs OAuth is separate and per-user.
3. **Multi-tenancy:** users do not share a library. Each user has their own records.
   Cached Discogs *release metadata* is shared across users (it is public and immutable).
4. **Deployment:** single-box Docker Compose on the Mac Studio, plus one native host service
   (see §7). Not Kubernetes.
5. **Offline:** the PWA requires network. No offline scan queue in v1.

---

## 4. Hard constraints — do not rediscover these

These were researched. They are the load-bearing facts.

### Discogs

- Rate limit is **60 req/min authenticated, 25 unauthenticated**, throttled **by source IP**, as a
  moving average over a 60-second window. Because it is keyed on IP, routing all users through one
  server pools them into a single bucket. Fine at this scale (a 500-record collection pull is ~10
  paginated requests) but it must be a *global* limiter, not per-user.
- Honor `X-Discogs-Ratelimit`, `X-Discogs-Ratelimit-Used`, `X-Discogs-Ratelimit-Remaining`.
- A unique `User-Agent` string is required on every request.
- **The browser almost certainly cannot call Discogs directly — no CORS headers.** Verify in one
  command before designing around it:
  ```bash
  curl -si -X OPTIONS "https://api.discogs.com/database/search?q=test" \
    -H "Origin: https://example.com" \
    -H "Access-Control-Request-Method: GET" | grep -i access-control
  ```
  If empty, all Discogs traffic must be server-proxied. This is why the PWA needs a server-side
  Discogs client regardless of the eventual native app.
- **A Discogs collection item is a release, not a track.** There is no per-track collection object.
  Track-level data (BPM, key, per-track tags) lives only in this app and has nowhere to sync to.
  Do not promise track sync in the UI.
- Subject to the Discogs API Terms of Use. Personal/small-scale is fine; re-check before any
  commercial use.

### BPM

- Discogs does not carry BPM. MusicBrainz does not carry BPM.
- AcousticBrainz stopped collecting data in 2022.
- Spotify's `GET /v1/audio-features` and `/v1/audio-analysis` are permanently deprecated for apps
  created after 2024-11-27 and return 403. Apps with prior extended access kept it; a new app
  cannot get this data.
- **GetSongBPM** (`https://api.getsong.co/`, key via `api_key` param or `X-API-KEY` header) is the
  chosen source. Free, but **a visible backlink to GetSongBPM.com is required or they suspend the
  account without notice** — the PWA must render it somewhere persistent.
- Coverage for 1960s–70s soul/funk 45s will be poor. Empty is an acceptable outcome. Manual entry
  must be available and must be marked unverified.

### Identification

- Full automation is not achievable. Build confirm-a-candidate into the primary flow, not as an
  error path. It is also the only source of labeled training data.
- 12" vinyl-only scanning is substantially harder than 7". LP labels often carry only a logo, side
  number, and small track list; the catalog number and barcode live on the sleeve and spine.
- Pressing variants are distinguished by matrix/runout codes etched in the deadwax, which a
  top-down photo cannot resolve. The app can identify a *release*; it generally cannot identify
  *which pressing*. Say so in the UI rather than guessing, because this is exactly what drives value.

---

## 5. Data model

### Provenance is the central design constraint

Every enrichable field carries where it came from. This is a column, not a UI convention.

```python
class Provenance(StrEnum):
    OBSERVED = "observed"  # OCR/VLM read it off this image; crop + confidence stored
    MATCHED = "matched"  # from an authoritative ID (Discogs release, MusicBrainz MBID)
    EXTERNAL = "external"  # third-party lookup joined on fuzzy text (GetSongBPM) — not trusted
    USER = "user"  # a human typed it
    INFERRED = "inferred"  # a model guessed. Never syncs out. Always visibly flagged.
```

Rules:

- **Only `MATCHED` data is ever pushed to Discogs.** `INFERRED` and `EXTERNAL` never leave the app.
- `EXTERNAL` and `USER` render with an "unverified" marker in the UI (this is the explicit
  requirement for BPM).
- A VLM is never asked to identify a record, only to transcribe what is visible. Identification
  happens in the matcher (§6.4) against a real database. This is the structural fix for the failure
  described in §1.

### Core tables

```
users                 id, email, password_hash, created_at
discogs_accounts      user_id, discogs_username, oauth_token_enc, oauth_secret_enc, connected_at
                      -- tokens encrypted at rest, key from env/keychain, NOT in the DB

scans                 id, user_id, original_image_path, taken_at, status, created_at
                      -- one uploaded photo, may contain many records

detections            id, scan_id, bbox, ellipse_params, homography, crop_path,
                      kind ENUM(label_7, label_12, sleeve_front, sleeve_back),
                      confidence
                      -- one physical record found within a scan

transcriptions        id, detection_id, raw_json, model_name, model_version, created_at
                      -- verbatim VLM output. Immutable. Re-runnable with a newer model.

records               id, user_id, detection_id NULL, discogs_release_id NULL,
                      status ENUM(unidentified, candidates_pending, confirmed, rejected),
                      confirmed_at, confirmed_by
                      -- the user's physical copy

record_fields         record_id, field_name, value, provenance, confidence, source_ref
                      -- EAV for enrichable fields; keeps provenance per field rather than
                      -- per record. Index on (record_id, field_name).

tracks                id, record_id, side, position, title, duration
track_fields          track_id, field_name, value, provenance, confidence, source_ref
                      -- bpm, musical_key live here

tags                  id, user_id, name, color
record_tags           record_id, tag_id
folders               id, user_id, name, discogs_folder_id NULL

discogs_release_cache discogs_release_id PK, payload_jsonb, fetched_at
                      -- shared across all users; public immutable data

sync_state            user_id, discogs_instance_id, discogs_release_id, record_id,
                      last_remote_snapshot_jsonb, last_synced_at, local_version
                      -- the three-way-merge base. See §6.6.
```

Note `discogs_instance_id`: a Discogs collection can hold the same release multiple times, each as
a distinct *instance* with its own folder, rating, notes, and custom field values. The instance_id,
not the release_id, is the sync key.

---

## 6. Pipeline

Five stages. Only stage 3 is expensive.

### 6.1 Segment

Find each record in the photo. Labels are the easy target: a saturated disc in a field of near-black
vinyl. HSV convert, threshold on saturation and value, find contours, fit ellipses, filter by area
and eccentricity. Pure OpenCV, CPU, ~100ms for a 50-record photo.

Sleeves: quad detection on edges, perspective-corrected.

Classify each detection as disc vs sleeve, and 7" vs 12" by the label-to-disc radius ratio
(a 7" label is proportionally much larger relative to the disc than a 12" label).

A fine-tuned YOLO-seg is the v2 upgrade once a few hundred confirmed detections exist.
**Do not start there.**

### 6.2 Rectify

Fit ellipse → warp to circle → crop to a fixed 640×640. Store the homography so the UI can overlay
results back onto the original photo (this is how the user maps a result to a physical record on the
floor — it was essential in the manual pass).

Rotation is unknown and arbitrary. Do not try to solve it geometrically; the VLM handles it.

### 6.3 Transcribe

A local VLM on each rectified crop. Classical OCR handles record labels badly: text sits on arcs, at
arbitrary rotation, and the label name is a stylized logo rather than type.

Prompt for strict JSON, `null` for anything not literally visible, per-field confidence, and text
**verbatim**. Explicitly instruct it not to identify or complete anything.

Target fields: `label_name`, `catalog_number`, `artist`, `title_a`, `title_b`, `composer_credits`,
`publisher`, `duration`, `rpm`, `stereo_mono`, `promo_markings`, `matrix_visible`, `other_text[]`.

The catalog number is the single highest-value field — it makes matching near-deterministic — and it
is also the smallest print on the label. Consider a second pass at higher resolution on the
label's outer ring specifically.

Interface:

```python
class Transcriber(Protocol):
    async def transcribe(self, crop: Path, kind: DetectionKind) -> Transcription: ...
```

Implementations: `MLXTranscriber` (default), `OllamaTranscriber`, `HostedTranscriber` (fallback).
Hardware choice must not leak into pipeline code.

### 6.4 Match

Noisy transcription → ranked Discogs candidates. In order of signal strength:

1. `catalog_number` + `label_name` → `GET /database/search?catno=…&label=…&format=…`
   Near-unique when readable. Always try first.
2. `barcode` (sleeve scans, post-1980) → near-unique.
3. `artist` + `title` + `label` + `format` → fuzzy search, then re-rank.
4. Re-rank the top ~10 by CLIP-embedding similarity between the user's crop and each candidate's
   Discogs thumbnail. Bounded cost, and it resolves the common "right song, wrong pressing" case.

Interface it behind `Matcher` so the local data-dump implementation (§9, phase 6) can swap in.

### 6.5 Confirm

Top three candidates with cover images, user taps one or "none of these". Nothing is written as
`MATCHED` without this step. Store the choice against the crop for future training.

Batch UX matters: a 50-record photo produces 50 confirmations. Design a fast swipe/grid flow, not
50 modal dialogs.

### 6.6 Two-way Discogs sync

The heaviest piece. Discogs has **no "changed since" endpoint for collections**, so:

- **Pull:** full paginated fetch of `GET /users/{u}/collection/folders/0/releases` (folder 0 = all),
  plus `GET /users/{u}/wants`. ~10 requests per 500 records. Scheduled + on-demand.
- **Diff:** three-way merge against `sync_state.last_remote_snapshot`. For each instance, compare
  (local, remote, last-known-common):
  - changed locally only → push
  - changed remotely only → pull
  - changed both → conflict
  - present locally, absent remotely → either re-push or tombstone (needs a rule; default: surface
    to the user, do not auto-delete)
  - present remotely, absent locally → import as a new `record` with `status=confirmed`,
    provenance `MATCHED`
- **Conflicts:** do not auto-resolve. Queue them in a review UI. Field-level, not record-level.
- **Push:** only `MATCHED` fields. Folders map to Discogs folders. Tags map to Discogs custom
  collection fields. Tracks do not map to anything.

Endpoints to verify against current docs before implementing (these are from memory, not confirmed):

```
GET    /users/{u}/collection/folders/{fid}/releases
POST   /users/{u}/collection/folders/{fid}/releases/{rid}          -> returns instance_id
DELETE /users/{u}/collection/folders/{fid}/releases/{rid}/instances/{iid}
GET    /users/{u}/collection/fields
POST   /users/{u}/collection/folders/{fid}/releases/{rid}/instances/{iid}/fields/{field_id}
GET    /users/{u}/wants
PUT    /users/{u}/wants/{rid}
DELETE /users/{u}/wants/{rid}
GET    /releases/{id}
GET    /database/search
```

Auth: **OAuth 1.0a per user**, not personal access tokens. The app never holds credentials and the
user can revoke. Store tokens encrypted; key lives outside the database.

---

## 7. Stack and deployment

Python throughout, per preference.

| Layer | Choice | Note |
|---|---|---|
| API | FastAPI | async; the Discogs client and VLM calls are both I/O-bound |
| DB | Postgres + pgvector | pgvector for the CLIP re-ranker embeddings |
| Queue | `arq` (or RQ) | the phone uploads and polls; never hold a connection through a 20s pipeline |
| CV | OpenCV + Pillow | segmentation, rectification |
| VLM | MLX-VLM, native on the host | see below |
| Embeddings | CLIP via MLX or sentence-transformers on MPS | |
| Frontend | PWA — React/Vite or plain, your call | `<input type="file" accept="image/*" capture="environment" multiple>` |

### Apple Silicon specifics — read this before writing the compose file

1. **No CUDA.** vLLM, bitsandbytes, and most CUDA-only inference stacks are out. Use **MLX-VLM**
   (fastest on Apple Silicon) or Ollama.
2. **Docker Desktop on macOS runs Linux containers in a VM with no Metal access.** A containerized
   VLM will fall back to CPU and be unusably slow. Therefore: **run the VLM server natively on the
   host** (launchd plist, bound to localhost), containerize everything else, and reach it from
   containers via `host.docker.internal`.
3. **Model sizing on 36GB unified memory** (shared with the OS — budget ~24GB usable):
   - Qwen2.5-VL 7B, 4-bit ≈ 6GB. Start here.
   - Qwen2.5-VL 32B, 4-bit ≈ 18GB. Fits, and will be meaningfully better on arced and stylized
     label text.
   - **Benchmark both on real label crops before committing.** Build a 50-crop golden set from the
     existing photos with hand-verified ground truth and measure field-level accuracy, especially
     catalog number. Do this in session one; it decides the model and sets a regression baseline.
4. **HTTPS is required for the PWA camera.** `getUserMedia` needs a secure context. The
   `capture` file-input path works over plain HTTP, but plan for TLS anyway — Tailscale, or Caddy
   with a Let's Encrypt DNS-01 challenge. This blocks testing on a phone if left to the end.

---

## 8. Compute budget

Per record scanned:

| Stage | Cost |
|---|---|
| Segment + rectify | 50–200ms CPU |
| VLM transcription | ~1–3s (7B, 4-bit, MLX); slower and better at 32B |
| Discogs match | 1–3 API calls, ~500ms |
| CLIP re-rank | ~100ms |

A 50-record photo is a few minutes of wall time. Storage: keep rectified 640px crops permanently
(~100KB each); make full-resolution originals opt-in. The Mac Studio is comfortably sufficient.

---

## 9. Phasing

Each phase ships something usable.

1. **Single 7" label, end to end.** Upload → crop → transcribe → Discogs candidates → confirm →
   store. No sync, no batch, no BPM. Includes the golden-set benchmark from §7.3.
2. **Batch.** Many records per photo, overlay results on the original, fast confirmation flow.
3. **Discogs OAuth + one-way push.** Collection, wantlist, folders, tags→custom fields.
   Get push correct and idempotent before attempting merge.
4. **Two-way sync.** Full pull, three-way merge, conflict review UI.
5. **12" sleeves.** Quad detection, barcode path, back-cover track listings.
6. **BPM enrichment.** GetSongBPM lookup (with the required backlink), manual entry, unverified
   markers throughout.
7. **Local Discogs data dump.** Monthly XML dumps, filtered to vinyl, streamed into Postgres with a
   trigram index. Removes rate limits from the matching path entirely; API then only serves writes
   to the user's own account. Biggest lever available — the `Matcher` interface exists so this can
   drop in without touching the pipeline.

Phase 3 before 4 is deliberate. Two-way merge on top of an unproven push path is how this stalls.

---

## 10. Open questions for the build

- Confirm the Discogs CORS result (§4) in session one; it settles whether the future native app can
  talk to Discogs directly or must keep using the server proxy.
- Verify every endpoint in §6.6 against current docs. They are from memory.
- Decide the tombstone rule: when a record vanishes from the remote collection, re-push or delete
  locally? Default proposed is "surface, never auto-delete."
- Decide whether tags→Discogs custom fields is one field per tag or one comma-joined field.
  Discogs limits the number of custom fields per user; check the cap.
- Retention policy for original uploads.

## 11. First session

1. Repo skeleton, Compose file, Postgres, FastAPI health check, native MLX service behind launchd.
2. Build the 50-crop golden set from the two existing rug photos with hand-verified ground truth.
3. Benchmark Qwen2.5-VL 7B vs 32B on it. Record field-level accuracy. Commit the harness.
4. Segmentation on those same two photos; measure recall against the 66 hand-marked records.

Steps 2–4 produce the regression suite everything else is built against. They are not setup work.
