# Developer shortcuts. Python runs in Docker, so these work the same on any machine.
RUN := docker compose --profile dev run --rm app

.DEFAULT_GOAL := help
.PHONY: help test lint fmt migrate seed api web eval

help:  ## List the available targets
	@grep -E '^[a-z]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-9s %s\n", $$1, $$2}'

test:  ## Start the test database and run the test suite
	docker compose up -d testdb
	$(RUN) python -m pytest

lint:  ## Check style and common mistakes
	$(RUN) python -m ruff check src tests
	$(RUN) python -m ruff format --check src tests

fmt:  ## Fix style automatically
	$(RUN) python -m ruff check --fix src tests
	$(RUN) python -m ruff format src tests

migrate:  ## Apply database migrations
	$(RUN) python -m alembic upgrade head

seed:  ## Load the demo company and data
	$(RUN) python -m frontdesk.seed

api:  ## Run the API on http://localhost:8000
	docker compose --profile dev run --rm -p 8000:8000 app uvicorn --factory frontdesk.api.main:create_default_app --host 0.0.0.0 --port 8000

web:  ## Run the web app on http://localhost:3000
	cd web && npm install && npm run dev

eval:  ## Score the safety guards and write eval/report.md
	$(RUN) python -m frontdesk.evals
