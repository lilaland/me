"""Matcher (HANDOFF.md §6.4): a noisy transcription -> ranked Discogs candidates.

Signals in order of strength: catalog number + label, barcode, then artist + title.
Each query is tried in turn and the first that yields anything is scored. Scoring
is fuzzy text similarity against what the transcription read, weighted towards
the catalog number, and `matched_on` records which fields agreed.

The matcher never writes MATCHED data. Only the user's confirmation (§6.5) does.
The CLIP re-rank of the top candidates against the crop (§6.4 step 4) hooks in via
`rerank`; it is what separates "right song, wrong pressing".
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rapidfuzz import fuzz, utils

from ..discogs.client import DiscogsClient
from .types import Candidate, DetectionKind, Transcription

FORMAT_FOR_KIND = {
    DetectionKind.LABEL_7: '7"',
    DetectionKind.LABEL_12: "LP",
    DetectionKind.SLEEVE_FRONT: "Vinyl",
    DetectionKind.SLEEVE_BACK: "Vinyl",
}
WEIGHTS = {"catalog_number": 0.5, "barcode": 0.5, "artist": 0.2, "title_a": 0.2, "label_name": 0.1}
AGREE = 0.85  # similarity at or above which a field counts as "matched on"

Reranker = Callable[[list[Candidate], Path], Awaitable[list[Candidate]]]


def normalize_catno(value: str) -> str:
    return re.sub(r"[^0-9A-Za-z]", "", value).upper()


def _sim(a: str, b: str) -> float:
    return fuzz.token_set_ratio(a, b, processor=utils.default_process) / 100.0


@dataclass
class DiscogsMatcher:
    client: DiscogsClient
    max_candidates: int = 10
    min_score: float = 0.35
    rerank: Reranker | None = None

    async def match(
        self, transcription: Transcription, kind: DetectionKind, crop: Path | None = None
    ) -> list[Candidate]:
        read = {
            name: transcription.value(name)
            for name in ("catalog_number", "label_name", "barcode", "artist", "title_a")
        }
        for params in self.queries(read, FORMAT_FOR_KIND[kind]):
            page = await self.client.search(**params)
            candidates = [self.score(result, read) for result in page.get("results", [])]
            candidates = [c for c in candidates if c.score >= self.min_score]
            if not candidates:
                continue
            candidates.sort(key=lambda c: -c.score)
            candidates = candidates[: self.max_candidates]
            if self.rerank is not None and crop is not None:
                candidates = await self.rerank(candidates, crop)
            return candidates
        return []

    @staticmethod
    def queries(read: Mapping[str, str | None], fmt: str) -> list[dict[str, Any]]:
        """Search parameter sets, strongest signal first. Each is a fallback for the last."""
        out: list[dict[str, Any]] = []
        if catno := read.get("catalog_number"):
            if label := read.get("label_name"):
                out.append({"catno": catno, "label": label, "format": fmt})
            out.append({"catno": catno, "format": fmt})  # label name is a logo; often misread
            out.append({"catno": catno})  # 7"/12" misclassified
        if barcode := read.get("barcode"):
            digits = re.sub(r"\D", "", barcode)
            if len(digits) >= 8:
                out.append({"barcode": digits})
        artist, title = read.get("artist"), read.get("title_a")
        if artist or title:
            params: dict[str, Any] = {"format": fmt}
            if artist:
                params["artist"] = artist
            if title:
                params["release_title"] = title
            if label := read.get("label_name"):
                params["label"] = label
            out.append(params)
            out.append({"q": " ".join(p for p in (artist, title) if p), "format": fmt})
        return out

    @staticmethod
    def score(result: Mapping[str, Any], read: Mapping[str, str | None]) -> Candidate:
        """Weighted similarity over the fields the transcription actually had."""
        artist_part, sep, title_part = str(result.get("title", "")).partition(" - ")
        if not sep:
            artist_part, title_part = "", artist_part
        labels = [str(x) for x in result.get("label") or []]
        sims: dict[str, float] = {}
        if (catno := read.get("catalog_number")) and result.get("catno"):
            a, b = normalize_catno(catno), normalize_catno(str(result["catno"]))
            sims["catalog_number"] = 1.0 if a and a == b else fuzz.ratio(a, b) / 100.0 * 0.8
        if (barcode := read.get("barcode")) and result.get("barcode"):
            digits = re.sub(r"\D", "", barcode)
            found = {re.sub(r"\D", "", str(b)) for b in result["barcode"]}
            sims["barcode"] = 1.0 if digits and digits in found else 0.0
        if (artist := read.get("artist")) and artist_part:
            sims["artist"] = _sim(artist, artist_part)
        if title := read.get("title_a"):
            sims["title_a"] = max(
                _sim(title, title_part), _sim(title, str(result.get("title", "")))
            )
        if (label := read.get("label_name")) and labels:
            sims["label_name"] = max(
                fuzz.partial_ratio(label, x, processor=utils.default_process) / 100.0
                for x in labels
            )
        weight = sum(WEIGHTS[k] for k in sims)
        score = sum(WEIGHTS[k] * s for k, s in sims.items()) / weight if weight else 0.0
        year = str(result.get("year") or "")
        return Candidate(
            discogs_release_id=int(result["id"]),
            title=title_part or str(result.get("title", "")),
            artist=artist_part or None,
            label=labels[0] if labels else None,
            catno=str(result["catno"]) if result.get("catno") else None,
            year=int(year) if year.isdigit() else None,
            format=", ".join(str(f) for f in result.get("format") or []) or None,
            thumb_url=result.get("thumb") or result.get("cover_image") or None,
            score=round(score, 3),
            matched_on=tuple(k for k, s in sims.items() if s >= AGREE),
        )
