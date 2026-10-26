.PHONY: dev test lint fmt up down logs migrate revision bench-seg bench-score

dev:            ## install everything for local development
	uv sync

test:
	uv run pytest -q

lint:
	uv run ruff check . && uv run ruff format --check .

fmt:
	uv run ruff format . && uv run ruff check --fix .

up:             ## start Postgres + API (the VLM runs natively: host/mlx/install_launchd.sh)
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f api

migrate:        ## apply migrations to the Compose database from the host
	VINYL_DATABASE_URL=postgresql+psycopg://vinyl:$${POSTGRES_PASSWORD:-vinyl}@127.0.0.1:5432/vinyl uv run alembic upgrade head

revision:       ## autogenerate a migration: make revision m="add foo"
	uv run alembic revision --autogenerate -m "$(m)"

bench-seg:
	uv run bench/segmentation_recall.py bench/golden/annotations/*.json --overlay data/overlays

bench-score:
	uv run bench/score.py bench/golden/predictions/*.jsonl --json bench/golden/results.json
