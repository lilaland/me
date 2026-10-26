# Native VLM service (Mac Studio)

`mlx_vlm.server` runs on the host under launchd, bound to `127.0.0.1:8080`. Everything
else runs in Docker and reaches it at `http://host.docker.internal:8080` (Docker Desktop
forwards that name to the host's loopback).

```bash
host/mlx/install_launchd.sh                                   # 7B 4-bit, the default
host/mlx/install_launchd.sh mlx-community/Qwen2.5-VL-32B-Instruct-4bit
curl -s http://127.0.0.1:8080/health                          # {"status":"healthy","loaded_model":...}
tail -f ~/Library/Logs/vinyl-mlx-vlm.log
launchctl bootout gui/$(id -u)/com.vinyl.mlx-vlm              # stop and remove
```

The first start creates `~/.vinyl/mlx` with `uv` and installs `mlx-vlm`; the first
request for a model downloads it from Hugging Face (6 GB for 7B 4-bit, ~18 GB for 32B).

For the benchmark, run the server by hand instead so switching models is a restart:

```bash
VINYL_VLM_MODEL=mlx-community/Qwen2.5-VL-7B-Instruct-4bit host/mlx/serve_vlm.sh
```

## Memory budget

Unified memory is shared with macOS, Docker Desktop's VM and Postgres. Set Docker
Desktop's memory limit low (Settings → Resources, ~3 GB is plenty for Postgres + the
API); its default can be half the machine.

| machine | usable for the model | fits | does not fit |
|---|---|---|---|
| MacBook Pro 24 GB | ~10–12 GB | Qwen2.5-VL 3B 4-bit (~3 GB), **7B 4-bit (~6 GB)**, 7B 8-bit (~9–10 GB) | 32B at any quantization (18 GB+ at 4-bit; macOS caps GPU-wired memory at ~75% of RAM) |
| Mac Studio 36 GB | ~24 GB | all of the above, 32B 4-bit (~18 GB) | 32B 8-bit |

The default (`7B 4-bit`) is the same on both; only `VINYL_VLM_MODEL` changes when
moving to the Studio. Expect a laptop to be 2–3x slower per crop than the Studio
(memory bandwidth), roughly 3–6 s per 640 px crop at 7B 4-bit, so a 50-record photo is
a few minutes. Keep it plugged in; sustained inference throttles on battery, and
launchd agents stop when the lid closes unless sleep is disabled.

Two models never fit at once; run one at a time. If the server was started without
`--model` it loads whichever model a request names, so `POST /unload` between models.

API: OpenAI-compatible `POST /v1/chat/completions` with `response_format` as a JSON
schema and images as `data:` URLs; `GET /health`. The app's `MLXTranscriber`
(`src/vinyl/pipeline/transcribe.py`) speaks exactly this.
