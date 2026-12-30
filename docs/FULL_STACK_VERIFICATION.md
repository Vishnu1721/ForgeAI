# Step 8: Full-stack verification

The default lite smoke only proves SQLite, in-process cache, simulated email and inline fulfillment. The full-stack check requires actual PostgreSQL/pgvector, Redis, Temporal server and worker, production-built Next.js, API and local Mailpit. It rejects an inline workflow or simulated email.

The dedicated GitHub Actions workflow **Full Stack Verification** starts fresh containers on an ephemeral runner and exercises the real services. It checks:

- PostgreSQL and Redis readiness (explicit dialect/backend).
- Exact two-product quotation total for the fresh demo seed, role-safe cost fields, human approval.
- Actual Temporal engine for send and acceptance; exactly one reserved sales order.
- Two immutable PDF signatures and SHA-256 hashes, successful SMTP outbox and captured Mailpit messages.
- Booked versus recognized revenue, no revenue recognition at shipment, exact delivery delta, Redis cache invalidation and replay safety.

No OpenAI key is required; the probe asserts deterministic extraction. No real emails go to external customers.

## Local reproduction (Docker Desktop)

Stop the normal running ForgeAI stack first to free the ports. This does not delete your volumes. Use a separate Compose project name to avoid altering your existing SQLite or PostgreSQL demo:

```bash
./scripts/start.sh stop
COMPOSE_PROJECT_NAME=forgeai-full-verify OPENAI_API_KEY= FORGE_SEED=demo FORGE_EMAIL_MODE=smtp ./scripts/start.sh full
python3 scripts/verify_full_stack.py --confirm-isolated-demo
```

This creates and fulfills one synthetic order in the isolated database. Do not run it against production or a database containing actual customer records. Start from a fresh verification project for exact seed prices. Inspect the actual services at http://localhost:3000, Temporal UI at http://localhost:8233 and Mailpit at http://localhost:8025.

When done (preserves the isolated data):
```bash
COMPOSE_PROJECT_NAME=forgeai-full-verify ./scripts/start.sh stop
./scripts/start.sh lite
```

CI removes only its own ephemeral project volumes. For a clean repeat locally, explicitly remove only your verification project after checking its name (this removes its synthetic data):
```bash
docker compose -p forgeai-full-verify --profile full down --volumes
```
