import json

import httpx
import pytest

from vinyl.config import Settings
from vinyl.pipeline.transcribe import (
    JSON_SCHEMA,
    SYSTEM_PROMPT,
    HostedTranscriber,
    MLXTranscriber,
    OllamaTranscriber,
    TranscriptionError,
    parse_transcription,
    transcriber_from_settings,
)
from vinyl.pipeline.types import TRANSCRIPTION_FIELDS, DetectionKind

GOOD = {name: {"value": None, "confidence": 0.0} for name in TRANSCRIPTION_FIELDS}
GOOD.update(
    {
        "label_name": {"value": "STAX", "confidence": 0.95},
        "catalog_number": {"value": "STA-0033", "confidence": 0.7},
        "artist": {"value": "  Johnnie Taylor ", "confidence": 0.9},
        "title_a": {"value": "", "confidence": 0.1},
    }
)
GOOD["other_text"] = ["45 RPM", " ", "Side 1"]


@pytest.fixture
def crop(tmp_path):
    p = tmp_path / "crop.png"
    p.write_bytes(b"\x89PNG\r\n\x1a\nfakepng")
    return p


def test_parse_strips_whitespace_and_turns_empty_into_null():
    t = parse_transcription(json.dumps(GOOD), model_name="m")
    assert t.value("artist") == "Johnnie Taylor"
    assert t.value("title_a") is None
    assert t.fields["catalog_number"].confidence == 0.7
    assert t.other_text == ["45 RPM", "Side 1"]
    assert t.raw == GOOD  # verbatim, never edited


def test_parse_accepts_fenced_json():
    t = parse_transcription("```json\n" + json.dumps(GOOD) + "\n```", model_name="m")
    assert t.value("label_name") == "STAX"


def test_parse_rejects_non_json_and_schema_violations():
    with pytest.raises(TranscriptionError) as e:
        parse_transcription("Stax Records, Johnnie Taylor", model_name="m")
    assert e.value.raw_text.startswith("Stax")
    bad = dict(GOOD, catalog_number={"value": "x", "confidence": 1.7})
    with pytest.raises(TranscriptionError):
        parse_transcription(json.dumps(bad), model_name="m")
    with pytest.raises(TranscriptionError):  # a missing field is a schema violation, not a null
        parse_transcription(
            json.dumps({"label_name": {"value": "x", "confidence": 1}}), model_name="m"
        )


def test_schema_covers_every_field_and_nothing_else():
    assert set(JSON_SCHEMA["required"]) >= set(TRANSCRIPTION_FIELDS)
    assert set(JSON_SCHEMA["properties"]) == set(TRANSCRIPTION_FIELDS) | {"other_text"}


def test_prompt_forbids_identification():
    assert "never identify" in SYSTEM_PROMPT
    assert "null" in SYSTEM_PROMPT


async def test_chat_completions_request_shape_and_parse(crop):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"model": "qwen-x", "choices": [{"message": {"content": json.dumps(GOOD)}}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        t = await MLXTranscriber("http://vlm:8080/", "qwen", client=client).transcribe(
            crop, DetectionKind.LABEL_7
        )
    assert seen["url"] == "http://vlm:8080/v1/chat/completions"
    assert seen["auth"] is None
    body = seen["body"]
    assert body["model"] == "qwen" and body["temperature"] == 0
    assert body["response_format"]["json_schema"]["schema"] == JSON_SCHEMA
    user = body["messages"][1]["content"]
    assert user[1]["image_url"]["url"].startswith("data:image/png;base64,")
    assert "7-inch" in user[0]["text"]
    assert t.model_version == "qwen-x" and t.value("label_name") == "STAX"


async def test_hosted_sends_bearer_token(crop):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer sk-test"
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(GOOD)}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        t = await HostedTranscriber(
            "https://api.example", "m", "sk-test", client=client
        ).transcribe(crop, DetectionKind.SLEEVE_FRONT)
    assert t.model_name == "m"


async def test_ollama_request_shape(crop):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200, json={"model": "qwen2.5vl:7b", "message": {"content": json.dumps(GOOD)}}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        t = await OllamaTranscriber(client=client).transcribe(crop, DetectionKind.LABEL_12)
    assert seen["url"] == "http://127.0.0.1:11434/api/chat"
    body = seen["body"]
    assert body["format"] == JSON_SCHEMA and body["stream"] is False
    assert len(body["messages"][1]["images"]) == 1
    assert t.value("catalog_number") == "STA-0033"


async def test_http_errors_propagate(crop):
    def handler(request):
        return httpx.Response(500, text="boom")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await MLXTranscriber("http://vlm", "m", client=client).transcribe(
                crop, DetectionKind.LABEL_7
            )


def test_factory_picks_backend():
    assert isinstance(transcriber_from_settings(Settings(vlm_backend="mlx")), MLXTranscriber)
    assert isinstance(transcriber_from_settings(Settings(vlm_backend="ollama")), OllamaTranscriber)
    with pytest.raises(ValueError):
        transcriber_from_settings(Settings(vlm_backend="hosted"))
    hosted = transcriber_from_settings(Settings(vlm_backend="hosted", vlm_api_key="k"))
    assert isinstance(hosted, HostedTranscriber) and hosted.api_key == "k"
