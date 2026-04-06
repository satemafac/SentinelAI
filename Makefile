frontend-dev:
	cd frontend && npm run dev

backend-install:
	./.venv/bin/pip install -r backend/requirements.txt

backend-dev:
	./.venv/bin/uvicorn backend.main:app --reload

playwright-install:
	./.venv/bin/python -m playwright install chromium

regression-harness:
	./.venv/bin/python -m backend.qa.regression_harness

db-upgrade:
	./.venv/bin/alembic -c backend/alembic.ini upgrade head

db-downgrade:
	./.venv/bin/alembic -c backend/alembic.ini downgrade base
