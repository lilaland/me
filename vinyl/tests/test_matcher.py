import httpx
import pytest

from fake_discogs import FakeDiscogs, make_app
from vinyl.discogs.client import DiscogsClient, RateLimiter
from vinyl.pipeline.match import DiscogsMatcher, normalize_catno
from vinyl.pipeline.types import TRANSCRIPTION_FIELDS, DetectionKind, FieldRead, Transcription


async def _no_sleep(_):
    pass


def transcription(**values):
    fields = {
        name: FieldRead(values.get(name), 0.9 if name in values else 0.0)
        for name in TRANSCRIPTION_FIELDS
    }
    return Transcription(fields=fields, model_name="test")


@pytest.fixture
def state():
    return FakeDiscogs()


@pytest.fixture
def matcher(state):
    http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make_app(state)), base_url="https://api.discogs.com"
    )
    client = DiscogsClient(
        "T/1",
        consumer_key="k",
        consumer_secret="s",
        http=http,
        limiter=RateLimiter(60, sleep=_no_sleep),
        sleep=_no_sleep,
    )
    return DiscogsMatcher(client)


def test_normalize_catno():
    assert normalize_catno(" sta-0009 ") == "STA0009" == normalize_catno("STA 0009")


async def test_catno_and_label_hit_ranks_both_pressings(matcher):
    t = transcription(
        catalog_number="STA 0009",
        label_name="STAX",
        artist="JOHNNIE TAYLOR",
        title_a="WHO'S MAKING LOVE",
    )
    out = await matcher.match(t, DetectionKind.LABEL_7)
    assert [c.discogs_release_id for c in out] == [1234, 5678] or [
        c.discogs_release_id for c in out
    ] == [5678, 1234]
    top = out[0]
    assert set(top.matched_on) == {"catalog_number", "label_name", "artist", "title_a"}
    assert top.score > 0.95 and top.artist == "Johnnie Taylor" and top.title == "Who's Making Love"
    assert top.label == "Stax" and top.year == 1968 and top.thumb_url.endswith("-150.jpg")
    assert (
        out[0].score == out[1].score
    )  # text cannot separate pressings: that is the CLIP re-rank's job


async def test_misread_label_falls_back_to_catno_only(matcher, state):
    t = transcription(catalog_number="STA-0009", label_name="Stox")
    out = await matcher.match(t, DetectionKind.LABEL_7)
    assert {c.discogs_release_id for c in out} == {1234, 5678}
    searches = [r["params"] for r in state.requests if r["path"] == "/database/search"]
    assert "label" in searches[0] and "label" not in searches[1]  # first with label, then without
    assert out[0].matched_on == ("catalog_number",)


async def test_kind_sets_the_format_filter(matcher, state):
    out = await matcher.match(transcription(catalog_number="ENS 1001"), DetectionKind.LABEL_12)
    assert [c.discogs_release_id for c in out] == [3456]
    assert state.requests[-1]["params"]["format"] == "LP"
    assert out[0].format == "Vinyl, LP, Album"


async def test_wrong_kind_still_finds_it_via_catno_only(matcher):
    out = await matcher.match(transcription(catalog_number="ENS-1001"), DetectionKind.LABEL_7)
    assert [c.discogs_release_id for c in out] == [3456]


async def test_barcode_path(matcher):
    out = await matcher.match(transcription(barcode="0 012345 678905"), DetectionKind.SLEEVE_BACK)
    assert [c.discogs_release_id for c in out] == [4567]


async def test_artist_and_title_fuzzy_path(matcher, state):
    out = await matcher.match(
        transcription(artist="AL GREEN", title_a="Lets Stay Together"), DetectionKind.LABEL_7
    )
    assert [c.discogs_release_id for c in out] == [2345]
    assert "artist" in out[0].matched_on and "title_a" in out[0].matched_on
    assert "catalog_number" not in out[0].matched_on


async def test_nothing_readable_makes_no_requests(matcher, state):
    assert await matcher.match(transcription(), DetectionKind.LABEL_7) == []
    assert state.requests == []


async def test_unknown_record_returns_empty(matcher):
    assert (
        await matcher.match(
            transcription(catalog_number="ZZZ-999", artist="Nobody"), DetectionKind.LABEL_7
        )
        == []
    )


async def test_rerank_hook_receives_top_candidates(matcher, tmp_path):
    seen = {}

    async def rerank(candidates, crop):
        seen["n"] = len(candidates)
        return list(reversed(candidates))

    matcher.rerank = rerank
    crop = tmp_path / "c.png"
    crop.write_bytes(b"x")
    out = await matcher.match(transcription(catalog_number="STA-0009"), DetectionKind.LABEL_7, crop)
    assert seen["n"] == 2 and len(out) == 2


def test_score_handles_results_without_separator():
    c = DiscogsMatcher.score(
        {"id": 1, "title": "Untitled", "catno": "X1"},
        {"catalog_number": "X-1", "title_a": "Untitled"},
    )
    assert (
        c.artist is None and c.title == "Untitled" and c.matched_on == ("catalog_number", "title_a")
    )
