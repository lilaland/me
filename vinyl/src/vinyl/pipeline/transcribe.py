"""Transcribe what is printed on a crop with a vision-language model (HANDOFF.md §6.3).

The model is asked only to *copy* visible text, field by field, as strict JSON
with a per-field confidence and null for anything not literally visible. It is
never asked what the record is: identification happens in the matcher against a
real database. That split is the structural fix for the failure in §1.

Three backends behind one Protocol so hardware never leaks into pipeline code:
MLXTranscriber (default, mlx_vlm.server on the Mac), OllamaTranscriber, and
HostedTranscriber (any OpenAI-compatible endpoint, as a fallback).
"""

from __future__ import annotations

import base64
import json
import mimetypes
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, Field, ValidationError, create_model

from ..config import Settings
from .types import TRANSCRIPTION_FIELDS, DetectionKind, FieldRead, Transcription


class TranscriptionError(RuntimeError):
    """The model returned something that is not a valid transcription."""

    def __init__(self, message: str, raw_text: str | None = None):
        super().__init__(message)
        self.raw_text = raw_text


class FieldOut(BaseModel):
    value: str | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


# One source of truth for the field list: the JSON schema sent to the model and the
# parser are both derived from TRANSCRIPTION_FIELDS, so they cannot drift apart.
TranscriptionOut = create_model(
    "TranscriptionOut",
    **{name: (FieldOut, ...) for name in TRANSCRIPTION_FIELDS},
    other_text=(list[str], Field(default_factory=list)),
)
JSON_SCHEMA: dict[str, Any] = TranscriptionOut.model_json_schema()

SYSTEM_PROMPT = (
    "You transcribe text printed on vinyl record labels and sleeves. Report only text that "
    "is literally visible in the image, copied character for character, keeping the original "
    "spelling, punctuation and capitalisation. Text may be curved around the label or rotated "
    "at any angle; read it anyway. You never identify the record, never complete a partial "
    "word or number from memory, never translate, and never normalise. If a field is not "
    "printed in the image its value is null. Confidence is your estimate from 0 to 1 that the "
    "characters you copied are exactly right. Answer with JSON only."
)

FIELD_GUIDE = {
    "label_name": "the record label's name as printed, often a stylised logo",
    "catalog_number": "the catalogue number, usually the smallest print near the label's edge "
    "or beside the title, e.g. STA-0033 or 45-2051",
    "barcode": "the digits printed under a barcode, if any",
    "artist": "the performing artist exactly as credited",
    "title_a": "the song or album title shown (side A if both sides are visible)",
    "title_b": "the side B title, only if visible on this image",
    "composer_credits": "writer or composer credits, typically in parentheses under the title",
    "publisher": "the music publisher and rights society, e.g. East/Memphis Music BMI",
    "duration": "a running time such as 2:45",
    "rpm": "the speed as printed, e.g. 45 or 33 1/3",
    "stereo_mono": "STEREO or MONO if printed",
    "promo_markings": "promotional or not-for-sale markings, verbatim",
    "matrix_visible": "any matrix or runout code printed or etched that is legible",
}

KIND_DESCRIPTION = {
    DetectionKind.LABEL_7: "the centre label of a 7-inch single",
    DetectionKind.LABEL_12: "the centre label of a 12-inch LP",
    DetectionKind.SLEEVE_FRONT: "the front of a record sleeve",
    DetectionKind.SLEEVE_BACK: "the back of a record sleeve",
}


def user_prompt(kind: DetectionKind) -> str:
    guide = "\n".join(f"- {name}: {desc}" for name, desc in FIELD_GUIDE.items())
    return (
        f"This image shows {KIND_DESCRIPTION[kind]}. Transcribe the printed text into the "
        "JSON schema you were given. Each field is an object with `value` (the exact text, or "
        "null if not visible) and `confidence`. Put every other legible string, verbatim, in "
        f"`other_text`. Do not guess.\n\nFields:\n{guide}"
    )


def image_data_uri(path: Path) -> str:
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}"


_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)


def parse_transcription(
    text: str, *, model_name: str, model_version: str | None = None, latency_ms: int = 0
) -> Transcription:
    """Validate raw model text into a Transcription. Raises TranscriptionError."""
    body = text
    if (m := _FENCE.match(text)) is not None:
        body = m.group(1)
    try:
        raw = json.loads(body)
    except json.JSONDecodeError as exc:
        raise TranscriptionError(f"model did not return JSON: {exc}", text) from exc
    try:
        out = TranscriptionOut.model_validate(raw)
    except ValidationError as exc:
        raise TranscriptionError(f"JSON does not match the schema: {exc}", text) from exc
    fields = {}
    for name in TRANSCRIPTION_FIELDS:
        read: FieldOut = getattr(out, name)
        value = read.value.strip() if isinstance(read.value, str) else None
        fields[name] = FieldRead(value or None, read.confidence)
    other = [t.strip() for t in out.other_text if isinstance(t, str) and t.strip()]
    return Transcription(
        fields=fields,
        other_text=other,
        raw=raw,
        model_name=model_name,
        model_version=model_version,
        latency_ms=latency_ms,
    )


@dataclass
class ChatCompletionsTranscriber:
    """Any OpenAI-compatible /v1/chat/completions server that accepts images.

    mlx_vlm.server, Ollama's /v1 route and hosted providers all speak this.
    """

    base_url: str
    model: str
    api_key: str | None = None
    timeout_s: float = 120.0
    max_tokens: int = 1024
    name: str = "chat-completions"
    client: httpx.AsyncClient | None = field(default=None, repr=False)  # injectable for tests

    def _payload(self, crop: Path, kind: DetectionKind) -> dict[str, Any]:
        return {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_prompt(kind)},
                        {"type": "image_url", "image_url": {"url": image_data_uri(crop)}},
                    ],
                },
            ],
            "max_tokens": self.max_tokens,
            "temperature": 0,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "transcription", "schema": JSON_SCHEMA},
            },
        }

    async def transcribe(self, crop: Path, kind: DetectionKind) -> Transcription:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        url = f"{self.base_url.rstrip('/')}/v1/chat/completions"
        started = time.perf_counter()
        data = await _post_json(
            self.client, url, self._payload(crop, kind), headers, self.timeout_s
        )
        latency_ms = int((time.perf_counter() - started) * 1000)
        try:
            text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise TranscriptionError(f"unexpected response shape: {data!r}"[:500]) from exc
        return parse_transcription(
            text, model_name=self.model, model_version=data.get("model"), latency_ms=latency_ms
        )


@dataclass
class MLXTranscriber(ChatCompletionsTranscriber):
    """Default: mlx_vlm.server running natively on the Mac Studio (host/mlx/)."""

    name: str = "mlx"


@dataclass
class HostedTranscriber(ChatCompletionsTranscriber):
    """Fallback: a hosted OpenAI-compatible endpoint. Requires api_key."""

    name: str = "hosted"


@dataclass
class OllamaTranscriber:
    """Ollama's native /api/chat, which takes base64 images and a JSON schema in `format`."""

    base_url: str = "http://127.0.0.1:11434"
    model: str = "qwen2.5vl:7b"
    timeout_s: float = 120.0
    name: str = "ollama"
    client: httpx.AsyncClient | None = field(default=None, repr=False)

    def _payload(self, crop: Path, kind: DetectionKind) -> dict[str, Any]:
        return {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": user_prompt(kind),
                    "images": [base64.b64encode(crop.read_bytes()).decode()],
                },
            ],
            "format": JSON_SCHEMA,
            "stream": False,
            "options": {"temperature": 0},
        }

    async def transcribe(self, crop: Path, kind: DetectionKind) -> Transcription:
        url = f"{self.base_url.rstrip('/')}/api/chat"
        started = time.perf_counter()
        data = await _post_json(self.client, url, self._payload(crop, kind), {}, self.timeout_s)
        latency_ms = int((time.perf_counter() - started) * 1000)
        try:
            text = data["message"]["content"]
        except (KeyError, TypeError) as exc:
            raise TranscriptionError(f"unexpected response shape: {data!r}"[:500]) from exc
        return parse_transcription(
            text, model_name=self.model, model_version=data.get("model"), latency_ms=latency_ms
        )


async def _post_json(
    client: httpx.AsyncClient | None, url: str, payload: dict, headers: dict, timeout_s: float
) -> dict:
    async def go(c: httpx.AsyncClient) -> dict:
        response = await c.post(url, json=payload, headers=headers, timeout=timeout_s)
        response.raise_for_status()
        return response.json()

    if client is not None:
        return await go(client)
    async with httpx.AsyncClient() as own:
        return await go(own)


def transcriber_from_settings(settings: Settings):
    """Pick the backend from VINYL_VLM_BACKEND; the pipeline only ever sees the Protocol."""
    key = settings.vlm_api_key.get_secret_value() if settings.vlm_api_key else None
    if settings.vlm_backend == "ollama":
        return OllamaTranscriber(settings.vlm_base_url, settings.vlm_model, settings.vlm_timeout_s)
    if settings.vlm_backend == "hosted":
        if not key:
            raise ValueError("VINYL_VLM_API_KEY is required for the hosted backend")
        return HostedTranscriber(
            settings.vlm_base_url, settings.vlm_model, key, settings.vlm_timeout_s
        )
    return MLXTranscriber(settings.vlm_base_url, settings.vlm_model, None, settings.vlm_timeout_s)
