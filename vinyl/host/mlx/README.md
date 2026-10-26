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

Memory: 36 GB unified, budget ~24 GB for the model. 7B and 32B at 4-bit do not fit
together; run one at a time. If the server was started without `--model` it loads
whichever model a request names, so `POST /unload` between models.

API: OpenAI-compatible `POST /v1/chat/completions` with `response_format` as a JSON
schema and images as `data:` URLs; `GET /health`. The app's `MLXTranscriber`
(`src/vinyl/pipeline/transcribe.py`) speaks exactly this.
