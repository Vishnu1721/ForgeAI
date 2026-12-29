# Verification

How to reproduce the results quoted in the README:

| What | Command |
|---|---|
| Backend tests (SQLite) | `pip install -r requirements-dev.txt && pytest -q` |
| Backend tests (PostgreSQL + Redis) | `docker compose up -d db redis`, then `FORGE_TEST_DATABASE_URL=postgresql://forgeai:forgeai-local-only@127.0.0.1:5432/forgeai FORGE_TEST_REDIS_URL=redis://127.0.0.1:6379/0 pytest -q` (the test schema is dropped and recreated, so use a disposable database) |
| Coverage | `pytest --cov=forgeai --cov=mock_services` |
| Scenario evaluation | `python -m forgeai.evaluation` writes `eval/reports/deterministic.{md,json}`. `--live` needs `OPENAI_API_KEY`. |
| Legacy component eval | `python evaluate.py` |
| Frontend | `cd frontend && npm ci && npm run lint && npm run typecheck && npm run build && npx playwright test` |
| Whole stack | `./scripts/start.sh full && ./scripts/smoke.sh` |
| Secrets and dependencies | `docker run --rm -v "$PWD:/repo" ghcr.io/gitleaks/gitleaks:v8.30.1 git /repo`, `pip-audit -r requirements.txt`, `cd frontend && npm audit` |

The demo tokens and role selector aren't production authentication; production mode disables them. The ERP/CRM are local mock services, and email is simulated or captured locally. No cloud deployment has been made.
