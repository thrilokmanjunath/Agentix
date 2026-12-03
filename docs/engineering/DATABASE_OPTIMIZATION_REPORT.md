# Database Optimization Report

SQLite (WAL, `synchronous=NORMAL`, already set before this work) holds transactional metadata only. Analytical data lives in Parquet files that the metadata rows point to. SQLite never stores dataset contents as BLOBs, either before or after this work.

| Finding | Change | Verification |
|---|---|---|
| No indexes behind the hot queries: job polling (`pipeline_stages.run_id`, every 3 s), `_latest_dataset_and_run` (`workflow_runs.dataset_id`), ownership filters (`datasets.owner_id`, `workflow_runs.owner_id`), chat history (`chat_messages(conversation_id, created_at)`) | `ensure_query_indexes()` runs `CREATE INDEX IF NOT EXISTS` at startup on both SQLite and Postgres | `EXPLAIN QUERY PLAN` shows `SEARCH … USING INDEX` instead of `SCAN` |
| `datasets.rows`, `columns` and `size_bytes` were never written (the UI showed "0 rows") | Values come from Parquet metadata in `ParserAgent` and are persisted by `data_service` | Test asserts real counts in `/dataset/list` |
| `size_bytes` was a 32-bit Integer (2 GB overflow on Postgres) | Changed to `BigInteger`; Postgres `ALTER … TYPE BIGINT` at startup | Model change; SQLite INTEGER is already 64-bit |
| A module-level orchestrator shared one SQLAlchemy Session across request threads and background tasks | One orchestrator (and session) per request | Code |
| Missing indexes on the session check per request (`user_sessions.id` is the PK) | Not needed: lookup by PK | — |
| Every login added a `user_sessions` row, and rows were never meaningful | Rows are now authoritative: `sid` in the JWT, checked on each request, revoked on logout | Identity tests |
| Identity migration safety | Consistent `sqlite3.backup` before the first change; idempotent | Migration tests |

**Deliberately not done:** `PRAGMA foreign_keys=ON`. The existing data has rows owned by placeholder ids, and enabling it now could turn ordinary inserts into IntegrityErrors on upgraded databases. Plan: first run an orphan audit (`PRAGMA foreign_key_check`), then enable it behind a migration.
