# Database and data infrastructure

## Engines

| Use | Engine | How |
|---|---|---|
| Production / full stack | PostgreSQL 17 + pgvector | `DATABASE_URL=postgresql://user:pass@host:5432/forgeai` |
| Lightweight local dev, unit tests | SQLite (WAL, `BEGIN IMMEDIATE` writer serialization) | leave `DATABASE_URL` unset; file at `FORGE_DB` (default `./forgeai.db`) |
| Cache | Redis 7 | `REDIS_URL=redis://host:6379/0`; falls back to a bounded in-process cache |

The schema is managed only through Alembic (`migrations/`). On startup the API runs
`alembic upgrade head` when `FORGE_AUTO_MIGRATE=true` (default). Disable that in multi-replica
deployments and run `alembic upgrade head` as a release step instead.

## Schema

```mermaid
erDiagram
  tenants ||--o{ products : owns
  tenants ||--o{ customers : owns
  product_categories ||--o{ products : groups
  products ||--|| inventory : stocks
  products ||--o{ price_history : "cost changes"
  products ||--o{ product_embeddings : "versioned vectors"
  discount_tiers ||--o{ customers : tier
  customers ||--o{ contacts : has
  customers ||--o{ contracts : "contract prices"
  products ||--o{ contracts : priced
  customers ||--o{ rfqs : sends
  rfqs ||--o| quotes : produces
  quotes ||--o{ quote_lines : itemizes
  products ||--o{ quote_lines : references
  quotes ||--o{ approvals : requires
  quotes ||--o| orders : "converts to (unique)"
  quotes ||--o{ outbox_messages : dispatches
  workflow_runs ||--o{ agent_steps : traces
  tenants ||--o{ audit_logs : records
  tenants ||--o{ sequences : numbering
```

Key integrity rules:

* `UNIQUE(tenant_id, sku)`, `UNIQUE(tenant_id, code)` and `UNIQUE(tenant_id, source_id)` (RFQs).
* `orders.quote_id` is unique, so a quote can never convert into two orders. `outbox_messages.idempotency_key` is unique.
* Check constraints: positive costs and contract prices, non-negative inventory, positive line quantities, discount tier `0 ≤ percent < 100`.
* `quotes.lock_version` is the SQLAlchemy optimistic-lock version. A concurrent change returns HTTP 409.
* Inventory rows are locked `FOR UPDATE` in product-id order during order conversion (PostgreSQL). SQLite serializes writers.
* Money is stored as integer cents (`BIGINT`) and margins as basis points.
* Every business table has `tenant_id`, and all repository queries filter on it (see `forgeai/services.py`).
* `product_embeddings.embedding` is `vector(256)` with an HNSW cosine index on PostgreSQL, and JSON on SQLite.

## Seed data

```sh
python -m forgeai.seed --profile demo      # 3 tenants, 319 + 80 + 65 products, 33/10/11 accounts, history
FORGE_SEED=demo uvicorn app:app            # seeds automatically when the database is empty
```

`minimal` reproduces the original prototype data set and is used by the test suite. All data is
synthetic and deterministic (fixed random seed). Companies and contacts are fictional and use
`.example` email domains.

## Migrating data

```sh
# Prototype key/value SQLite (forge.db) -> relational schema (SQLite or PostgreSQL)
python -m forgeai.tools.migrate_data legacy --source forge.db --target postgresql://forgeai:...@127.0.0.1:5432/forgeai

# Relational SQLite -> PostgreSQL (target must be empty; identity sequences are advanced)
python -m forgeai.tools.migrate_data copy --source forgeai.db --target postgresql://forgeai:...@127.0.0.1:5432/forgeai
```

Both modes write in a single target transaction and print per-table row counts.

## Backup and recovery

PostgreSQL (Docker Compose service `db`):

```sh
# Logical backup (consistent snapshot, compressed custom format)
docker compose exec -T db pg_dump -U forgeai -d forgeai -Fc > backups/forgeai-$(date +%Y%m%d-%H%M).dump
# Verify the archive is readable
pg_restore --list backups/forgeai-YYYYMMDD-HHMM.dump | head
# Restore into an empty database
docker compose exec -T db createdb -U forgeai forgeai_restore
docker compose exec -T db pg_restore -U forgeai -d forgeai_restore --no-owner < backups/forgeai-YYYYMMDD-HHMM.dump
# Point DATABASE_URL at forgeai_restore, start the API, and check /readyz
```

Recommendations for a real deployment:

* Take nightly `pg_dump` backups plus continuous WAL archiving (for example pgBackRest or a managed service's PITR) for point-in-time recovery.
* Encrypt backups at rest, keep them off-host, and test a restore at least monthly.
* Run `alembic upgrade head` only after a fresh backup. Every migration has a `downgrade`.

SQLite (local development only): stop the API, then run `sqlite3 forgeai.db ".backup forgeai-backup.db"`.
To restore, copy the backup file back.

Redis holds only disposable cache entries and rate-limit counters, so it needs no backup.
