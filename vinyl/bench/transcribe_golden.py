"""Run a transcriber over the golden crops and save its predictions.

    uv run bench/transcribe_golden.py --model mlx-community/Qwen2.5-VL-7B-Instruct-4bit \
        --out bench/golden/predictions/qwen2.5-vl-7b-4bit.jsonl

Reads the crop list and kinds from ground_truth.jsonl, writes one JSON line per
crop (verbatim fields, other_text, latency, or an error). Resumable: crops already
in the output file are skipped, so a crashed run picks up where it stopped.
Swap models by restarting mlx_vlm.server with another --model (or POST /unload
first); both 7B and 32B 4-bit do not fit in memory at once.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from score import DEFAULT_TRUTH, load_jsonl
from vinyl.config import Settings
from vinyl.pipeline.transcribe import TranscriptionError, transcriber_from_settings
from vinyl.pipeline.types import DetectionKind


async def run(args: argparse.Namespace) -> int:
    settings = Settings(
        vlm_backend=args.backend,
        vlm_base_url=args.base_url or Settings().vlm_base_url,
        vlm_model=args.model,
        vlm_timeout_s=args.timeout,
    )
    transcriber = transcriber_from_settings(settings)
    rows = load_jsonl(args.truth)
    done = {r["crop"] for r in load_jsonl(args.out)} if args.out.exists() else set()
    todo = [r for r in rows if r["crop"] not in done]
    print(f"{len(todo)} crops to transcribe with {transcriber.name}:{args.model}, {len(done)} done")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    sem = asyncio.Semaphore(args.concurrency)

    async def one(row: dict) -> dict:
        crop = args.truth.parent / "crops" / row["crop"]  # crops sit next to the truth file
        kind = DetectionKind(row.get("kind", "label_7"))
        out = {"crop": row["crop"], "model": args.model, "backend": args.backend}
        async with sem:
            try:
                t = await transcriber.transcribe(crop, kind)
            except TranscriptionError as exc:
                out.update(error=str(exc)[:500], raw_text=exc.raw_text, latency_ms=None)
            except Exception as exc:  # network, HTTP, timeouts: record and keep going
                out.update(error=f"{type(exc).__name__}: {exc}"[:500], latency_ms=None)
            else:
                out.update(
                    fields={
                        k: {"value": v.value, "confidence": v.confidence}
                        for k, v in t.fields.items()
                    },
                    other_text=t.other_text,
                    latency_ms=t.latency_ms,
                    model_version=t.model_version,
                )
        return out

    with args.out.open("a") as fh:
        for coro in asyncio.as_completed([one(r) for r in todo]):
            result = await coro
            fh.write(json.dumps(result) + "\n")
            fh.flush()
            status = "ERR " if result.get("error") else f"{result.get('latency_ms', 0):5d}ms"
            cat = (result.get("fields") or {}).get("catalog_number", {}).get("value")
            print(f"  {status}  {result['crop']:32}  catno={cat!r}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--backend", choices=["mlx", "ollama", "hosted"], default="mlx")
    parser.add_argument("--model", required=True)
    parser.add_argument("--base-url", help="override VINYL_VLM_BASE_URL")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--truth", type=Path, default=DEFAULT_TRUTH)
    parser.add_argument(
        "--concurrency", type=int, default=1, help="keep at 1 for a single local GPU"
    )
    parser.add_argument("--timeout", type=float, default=180.0)
    args = parser.parse_args(argv)
    if not args.truth.exists():
        print(f"{args.truth} does not exist; run bench/build_golden.py first", file=sys.stderr)
        return 1
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
