"""Database schema (HANDOFF.md §5).

Provenance is a column on every enrichable field, kept per field (EAV) rather
than per record, so one record can hold an OBSERVED artist read off the label
next to the MATCHED artist from Discogs. Sync keys on the Discogs *instance*,
not the release: a collection can hold the same release several times.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .pipeline.types import DetectionKind
from .provenance import Provenance


class ScanStatus(StrEnum):
    UPLOADED = "uploaded"
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"


class RecordStatus(StrEnum):
    UNIDENTIFIED = "unidentified"
    CANDIDATES_PENDING = "candidates_pending"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


def _enum(kind: type[StrEnum], name: str) -> Enum:
    # Store the enum *values* ("observed"), not the Python names ("OBSERVED").
    return Enum(kind, name=name, values_callable=lambda e: [m.value for m in e])


class Base(DeclarativeBase):
    pass


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(primary_key=True, default=uuid.uuid4)


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = _uuid_pk()
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)  # Argon2
    created_at: Mapped[datetime] = _created_at()


class DiscogsAccount(Base):
    """Per-user OAuth 1.0a tokens. Encrypted at rest; the key lives outside the DB."""

    __tablename__ = "discogs_accounts"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    discogs_username: Mapped[str] = mapped_column(String(255), nullable=False)
    oauth_token_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    oauth_secret_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    connected_at: Mapped[datetime] = _created_at()


class Scan(Base):
    """One uploaded photo; may contain many records."""

    __tablename__ = "scans"

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    original_image_path: Mapped[str] = mapped_column(Text, nullable=False)
    taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[ScanStatus] = mapped_column(
        _enum(ScanStatus, "scan_status"), nullable=False, default=ScanStatus.UPLOADED
    )
    created_at: Mapped[datetime] = _created_at()

    detections: Mapped[list[Detection]] = relationship(
        back_populates="scan", cascade="all, delete-orphan"
    )


class Detection(Base):
    """One physical record found within a scan."""

    __tablename__ = "detections"

    id: Mapped[uuid.UUID] = _uuid_pk()
    scan_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("scans.id", ondelete="CASCADE"), nullable=False, index=True
    )
    bbox: Mapped[dict] = mapped_column(JSONB, nullable=False)  # {"x","y","w","h"} original pixels
    ellipse_params: Mapped[dict] = mapped_column(
        JSONB, nullable=False
    )  # {"cx","cy","axes","angle_deg"}
    homography: Mapped[list | None] = mapped_column(JSONB)  # 9 floats, row-major, original -> crop
    crop_path: Mapped[str | None] = mapped_column(Text)
    kind: Mapped[DetectionKind] = mapped_column(
        _enum(DetectionKind, "detection_kind"), nullable=False
    )
    confidence: Mapped[float] = mapped_column(Float, nullable=False)

    scan: Mapped[Scan] = relationship(back_populates="detections")
    transcriptions: Mapped[list[Transcription]] = relationship(
        back_populates="detection", cascade="all, delete-orphan"
    )


class Transcription(Base):
    """Verbatim VLM output. Immutable; re-run with a newer model adds a row."""

    __tablename__ = "transcriptions"

    id: Mapped[uuid.UUID] = _uuid_pk()
    detection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("detections.id", ondelete="CASCADE"), nullable=False, index=True
    )
    raw_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    model_name: Mapped[str] = mapped_column(String(255), nullable=False)
    model_version: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = _created_at()

    detection: Mapped[Detection] = relationship(back_populates="transcriptions")


class Record(Base):
    """The user's physical copy."""

    __tablename__ = "records"

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    detection_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("detections.id", ondelete="SET NULL")
    )
    discogs_release_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    status: Mapped[RecordStatus] = mapped_column(
        _enum(RecordStatus, "record_status"), nullable=False, default=RecordStatus.UNIDENTIFIED
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmed_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = _created_at()

    fields: Mapped[list[RecordField]] = relationship(
        back_populates="record", cascade="all, delete-orphan"
    )
    tracks: Mapped[list[Track]] = relationship(
        back_populates="record", cascade="all, delete-orphan"
    )


class RecordField(Base):
    """EAV for enrichable fields; provenance per field, not per record."""

    __tablename__ = "record_fields"
    __table_args__ = (Index("ix_record_fields_record_field", "record_id", "field_name"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    record_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("records.id", ondelete="CASCADE"), nullable=False
    )
    field_name: Mapped[str] = mapped_column(String(64), nullable=False)
    value: Mapped[str | None] = mapped_column(Text)
    provenance: Mapped[Provenance] = mapped_column(_enum(Provenance, "provenance"), nullable=False)
    confidence: Mapped[float | None] = mapped_column(Float)
    source_ref: Mapped[str | None] = mapped_column(
        Text
    )  # transcription id, Discogs release id, API URL...

    record: Mapped[Record] = relationship(back_populates="fields")


class Track(Base):
    __tablename__ = "tracks"

    id: Mapped[uuid.UUID] = _uuid_pk()
    record_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("records.id", ondelete="CASCADE"), nullable=False, index=True
    )
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    position: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    duration: Mapped[str | None] = mapped_column(String(16))

    record: Mapped[Record] = relationship(back_populates="tracks")
    fields: Mapped[list[TrackField]] = relationship(
        back_populates="track", cascade="all, delete-orphan"
    )


class TrackField(Base):
    """bpm, musical_key, per-track tags. Never syncs to Discogs: there is no per-track object."""

    __tablename__ = "track_fields"
    __table_args__ = (Index("ix_track_fields_track_field", "track_id", "field_name"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    track_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False
    )
    field_name: Mapped[str] = mapped_column(String(64), nullable=False)
    value: Mapped[str | None] = mapped_column(Text)
    provenance: Mapped[Provenance] = mapped_column(_enum(Provenance, "provenance"), nullable=False)
    confidence: Mapped[float | None] = mapped_column(Float)
    source_ref: Mapped[str | None] = mapped_column(Text)

    track: Mapped[Track] = relationship(back_populates="fields")


class Tag(Base):
    __tablename__ = "tags"
    __table_args__ = (UniqueConstraint("user_id", "name"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    color: Mapped[str | None] = mapped_column(String(16))


class RecordTag(Base):
    __tablename__ = "record_tags"

    record_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("records.id", ondelete="CASCADE"), primary_key=True
    )
    tag_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True
    )


class Folder(Base):
    __tablename__ = "folders"
    __table_args__ = (UniqueConstraint("user_id", "name"),)

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    discogs_folder_id: Mapped[int | None] = mapped_column(BigInteger)


class DiscogsReleaseCache(Base):
    """Shared across all users: public, immutable release metadata."""

    __tablename__ = "discogs_release_cache"

    discogs_release_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    fetched_at: Mapped[datetime] = _created_at()


class SyncState(Base):
    """Three-way-merge base per Discogs collection instance (HANDOFF.md §6.6)."""

    __tablename__ = "sync_state"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    discogs_instance_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    discogs_release_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    record_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("records.id", ondelete="SET NULL"), index=True
    )
    last_remote_snapshot: Mapped[dict | None] = mapped_column(JSONB)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    local_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
