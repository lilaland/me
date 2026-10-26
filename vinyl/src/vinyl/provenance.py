"""Provenance: where every enrichable field value came from.

This is the central design constraint (HANDOFF.md §5). It is a database
column, not a UI convention, and the rules below are the only place the
policy lives. Anything that decides what to push to Discogs or how to mark
a value in the UI must go through these helpers.
"""

from __future__ import annotations

from enum import StrEnum


class Provenance(StrEnum):
    OBSERVED = "observed"  # OCR/VLM read it off this image; crop + confidence stored
    MATCHED = "matched"  # from an authoritative ID (Discogs release, MusicBrainz MBID)
    EXTERNAL = "external"  # third-party lookup joined on fuzzy text (GetSongBPM); not trusted
    USER = "user"  # a human typed it
    INFERRED = "inferred"  # a model guessed. Never syncs out. Always visibly flagged.


# Only MATCHED data is ever pushed to Discogs.
SYNCABLE: frozenset[Provenance] = frozenset({Provenance.MATCHED})

# Rendered with an "unverified" marker in the UI (the explicit requirement for BPM).
UNVERIFIED: frozenset[Provenance] = frozenset({Provenance.EXTERNAL, Provenance.USER})


def may_sync_out(provenance: Provenance) -> bool:
    """True only for values that may leave the app (be written to Discogs)."""
    return provenance in SYNCABLE


def display_marker(provenance: Provenance) -> str | None:
    """The marker the UI must show next to a value, or None for none.

    INFERRED gets its own marker rather than "unverified": an unverified value
    was at least typed or looked up; an inferred one was guessed by a model.
    """
    if provenance is Provenance.INFERRED:
        return "inferred"
    if provenance in UNVERIFIED:
        return "unverified"
    return None
