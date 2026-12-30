# Step 9 — Local mock ERP / CRM integration verification

The full profile contains independent mock ERP and CRM HTTP services. These are synthetic, local stand-ins, not vendor APIs or production connections. The CI workflow runs this probe against a fresh isolated Docker Compose project.

## Run locally

From the repository root, with Docker Desktop running. Stop the normal ForgeAI project first to free its ports; this keeps its existing volumes. Do not use production or real customer data. The verifier intentionally syncs existing synthetic orders and creates, ships, and delivers a new one.

```bash
./scripts/start.sh stop
COMPOSE_PROJECT_NAME=forgeai-integrations-verify OPENAI_API_KEY= FORGE_SEED=demo FORGE_EMAIL_MODE=smtp ./scripts/start.sh full
python3 scripts/verify_mock_integrations.py --confirm-isolated-demo
```

Expected gates:
- Healthy configured mock ERP and CRM over real HTTP; sales cannot initiate sync.
- Deliberate seeded reconciliation drift; full item, stock and account pull; zero unchanged records in incremental pull; repaired source-master drift.
- RFQ approval, send and acceptance; actual ERP order with correct external reference, line quantities and total; actual CRM activity; replay does not duplicate either.
- Simulated ERP warehouse shipment and delivery events propagate to ForgeAI, with revenue recognized only once and only at delivery.
- Final reconciliation reports no linked order total/reference mismatches.

The CLI accepts loopback endpoints only and uses the published development credentials for these local mocks. It does not accept vendor credentials. Historical fixture orders may legitimately be rejected by a mock source; this probe requires successful sync of its own order and checks the resulting remote records explicitly. Reconciliation need not be globally zero if an unrelated local record is absent in the external fixture.

After verification, shut down only the isolated demo project (retains its volumes):

```bash
COMPOSE_PROJECT_NAME=forgeai-integrations-verify ./scripts/start.sh stop
```

To repeat from a genuinely fresh fixture, use a new Compose project name or explicitly remove only that verification project's synthetic volumes. Never reset the normal project to run this check.
