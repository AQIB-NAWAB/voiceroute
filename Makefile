.PHONY: install dev-api dev-worker dev-web test lint up down sip-setup

install:
	uv sync --extra dev
	cd web && npm install

dev-api:
	uv run uvicorn api.main:app --reload --port 8000

dev-worker:
	uv run python -m worker.main dev

dev-web:
	cd web && npm run dev

test:
	uv run pytest -v

lint:
	uv run ruff check worker api

up:
	docker compose up --build -d

down:
	docker compose down

sip-setup:
	uv run python -m api.sip_admin --agent agents/demo-receptionist.yaml
