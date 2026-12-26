.PHONY: setup run docker clean format lint typecheck test ci deployment corpus grow tag corpus-validate eval eval-graded eval-pool eval-gate eval-export providers tune requirements migrate migration migrate-check


setup:
	( command -v python3.11 >/dev/null 2>&1 && python3.11 -m venv .venv ) || python3 -m venv .venv
	source .venv/bin/activate && \
	python -V && \
	pip install -U pip && \
	pip install -e '.[dev]'

run: setup
	set -a; source .env; set +a; \
	.venv/bin/uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

docker:
	docker build -t terror-reco:latest .
	docker run --env-file .env -p 8000:8000 terror-reco:latest

clean:
	rm -rf .venv
	find . -type d -name "__pycache__" -exec rm -rf {} +
	find . -type f -name "*.pyc" -delete

format:
	# Auto-fix what we can, but don't fail the target if some issues remain
	ruff check . --fix || true
	black . || true

lint:
	ruff check .
	black --check .

typecheck:
	mypy app

test:
	pytest -q

# Build the horror corpus offline (resumable; safe to re-run after a failure)
corpus:
	set -a; source .env; set +a; \
	.venv/bin/python scripts/build_corpus.py --target 500 --resume

# Add the next most-voted horror films the corpus lacks (see scripts/grow_corpus.py).
# Spends one OMDb request per film; the free key allows 1,000 a day.
grow:
	set -a; source .env; set +a; \
	.venv/bin/python scripts/grow_corpus.py --add 40

corpus-validate:
	.venv/bin/python scripts/build_corpus.py --validate-only

# Regenerate the pinned requirements the Docker image installs from.
# Keep in sync with uv.lock; CI verifies the lock, this keeps the image honest.
requirements:
	uv export --frozen --no-hashes --no-dev --no-emit-project --format requirements-txt -o requirements.txt

# Write out the films that carry predicted tags, with the prompt for a proper
# tagging pass (see scripts/tag_pass.py and docs/corpus-growth.md).
tag:
	.venv/bin/python scripts/tag_pass.py export

# Export an evaluation set from real user feedback (see docs/evaluation-baseline.md)
eval-export:
	.venv/bin/python scripts/export_eval_set.py

# Database migrations
migrate:
	.venv/bin/python -m alembic upgrade head

migration:
	@test -n "$(m)" || (echo 'usage: make migration m="describe the change"'; exit 1)
	.venv/bin/python -m alembic revision --autogenerate -m "$(m)"

migrate-check:
	.venv/bin/python -m alembic check

# Grid-search blend weights (see docs/evaluation-baseline.md before shipping any)
tune:
	.venv/bin/python scripts/tune_weights.py

# Score the recommender against the gold test set (see docs/evaluation-baseline.md)
eval:
	.venv/bin/python scripts/run_eval.py --runs 10

# Refresh the where-to-watch snapshot (availability goes stale within weeks;
# .github/workflows/refresh-data.yml does this weekly)
providers:
	.venv/bin/python scripts/fetch_watch_providers.py

# Score against the pooled graded judgments in eval/judgments.json (55 moods)
eval-graded:
	.venv/bin/python scripts/graded_eval.py score --per-mood

# List films the rankers return that nobody has judged yet (eval/to_judge.json)
eval-pool:
	.venv/bin/python scripts/graded_eval.py pool

# Rebuild the frozen eval slice that CI replays (tests/test_eval_gate.py).
# Needed after any intended change to corpus text or embedding_text().
eval-gate:
	.venv/bin/python scripts/eval_gate.py

deployment:
	python scripts/manual/manual_deployment.py
	python scripts/manual/manual_deployment_simple.py || true
	python scripts/manual/deployment_checklist.py || true

ci: lint typecheck test
