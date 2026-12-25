# Dev shortcuts (the development stack, docker-compose.yml)

.PHONY: up down logs migrate test-backend test-frontend revision

up:
	docker compose up -d

down:
	docker compose down

logs:
	docker compose logs -f

# Run after: make up
migrate:
	docker compose exec backend alembic upgrade head

# No seed target: the seed script was removed in NI-2 b1. A fresh
# database is set up through the first run at /setup in the browser.

# Backend tests (needs test DB running)
test-backend:
	docker compose exec backend pytest

# Frontend type check and tests
test-frontend:
	docker compose exec frontend npx tsc --noEmit
	docker compose exec frontend npx vitest run

# Generate fresh Alembic revision after model changes
revision:
	docker compose exec backend alembic revision --autogenerate -m "$(MSG)"
