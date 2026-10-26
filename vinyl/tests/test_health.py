from fastapi.testclient import TestClient

from vinyl.app import create_app
from vinyl.config import Settings


def _settings():
    return Settings(
        database_url="postgresql+psycopg://x:y@localhost:1/nowhere",
        vlm_base_url="http://127.0.0.1:1",
    )


async def _up():
    return True


async def _down():
    return False


async def _vlm_ok():
    return {"status": "ok", "model": "test-model"}


def test_health_ok_when_db_and_vlm_up():
    app = create_app(_settings(), db_probe=_up, vlm_probe=_vlm_ok)
    with TestClient(app) as client:
        r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "db": "ok", "vlm": {"status": "ok", "model": "test-model"}}


def test_health_is_503_without_db():
    app = create_app(_settings(), db_probe=_down, vlm_probe=_vlm_ok)
    with TestClient(app) as client:
        r = client.get("/health")
    assert r.status_code == 503
    assert r.json()["db"] == "unreachable"


def test_health_stays_200_when_only_vlm_is_down():
    app = create_app(_settings(), db_probe=_up)  # real probe against a closed port
    with TestClient(app) as client:
        r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["vlm"] == {"status": "unreachable"}


async def test_real_db_probe_reports_down_for_closed_port():
    from vinyl.app import probe_db
    from vinyl.db import make_engine

    engine = make_engine("postgresql+psycopg://x:y@127.0.0.1:1/nowhere")
    try:
        assert await probe_db(engine) is False
    finally:
        await engine.dispose()
