"""Applies the migrations to a real Postgres. Skipped unless VINYL_TEST_DATABASE_URL is set."""

import os

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

URL = os.environ.get("VINYL_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="VINYL_TEST_DATABASE_URL not set")

EXPECTED_TABLES = {
    "users",
    "discogs_accounts",
    "scans",
    "detections",
    "transcriptions",
    "records",
    "record_fields",
    "tracks",
    "track_fields",
    "tags",
    "record_tags",
    "folders",
    "discogs_release_cache",
    "sync_state",
}


@pytest.fixture
def alembic_cfg():
    engine = create_engine(URL)
    with engine.begin() as conn:  # a dedicated test database: start from nothing every time
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    engine.dispose()
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", URL)
    return cfg


def test_upgrade_downgrade_upgrade(alembic_cfg):
    command.upgrade(alembic_cfg, "head")
    engine = create_engine(URL)
    try:
        tables = set(inspect(engine).get_table_names()) - {"alembic_version"}
        assert tables == EXPECTED_TABLES
        with engine.connect() as conn:
            labels = (
                conn.execute(text("SELECT unnest(enum_range(NULL::provenance))::text"))
                .scalars()
                .all()
            )
            assert set(labels) == {"observed", "matched", "external", "user", "inferred"}
            idx = {i["name"] for i in inspect(engine).get_indexes("record_fields")}
            assert "ix_record_fields_record_field" in idx
        command.downgrade(alembic_cfg, "base")
        assert set(inspect(engine).get_table_names()) - {"alembic_version"} == set()
        with engine.connect() as conn:  # enum types must go too, or the next upgrade fails
            n = conn.execute(
                text(
                    "SELECT count(*) FROM pg_type WHERE typname IN "
                    "('provenance', 'scan_status', 'record_status', 'detection_kind')"
                )
            ).scalar()
            assert n == 0
        command.upgrade(alembic_cfg, "head")
    finally:
        engine.dispose()


def test_models_match_migrations(alembic_cfg):
    """Autogenerate must find nothing to do after upgrading: models and migration agree."""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from vinyl.models import Base

    command.upgrade(alembic_cfg, "head")
    engine = create_engine(URL)
    try:
        with engine.connect() as conn:
            diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
        assert diff == [], diff
    finally:
        engine.dispose()
