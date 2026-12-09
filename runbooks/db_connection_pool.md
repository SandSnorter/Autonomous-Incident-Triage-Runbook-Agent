# Runbook: Database connection pool exhaustion

Keywords: connection pool, QueuePool limit reached, pool exhausted, too many connections,
connection timed out, slow query, retry storm, db_pool_active

## Symptoms
- `QueuePool limit of size N overflow M reached, connection timed out` in the logs.
- `db_pool_active` pinned at `db_pool_max` (for example 20/20).
- Requests that touch the database hang until the pool timeout (often 30s), then return 500/504.
- CPU and memory of the service look normal; latency and error rate are high.

## Verify
1. Confirm saturation from the service metrics (`db_pool_active` vs `db_pool_max`).
2. See what the connections are doing (read-only):
   `psql -c "SELECT state, count(*) FROM pg_stat_activity GROUP BY state;"`
   `psql -c "SELECT pid, now() - query_start AS runtime, left(query, 80) FROM pg_stat_activity WHERE state <> 'idle' ORDER BY runtime DESC LIMIT 10;"`
3. Classify the cause:
   - Many `idle in transaction` connections after a deploy -> connection leak (session not
     closed / missing `async with session:`).
   - Many long-running identical queries -> slow query, usually a missing index (`EXPLAIN` it).
   - Query volume far above baseline -> retry storm or runaway worker.

## Safe remediation
- Connection leak from a deploy: roll back the deploy (see Rollback), then fix the session
  handling so every checkout is returned (context manager / `finally: session.close()`).
- Missing index: create it without blocking writes:
  `CREATE INDEX CONCURRENTLY idx_<table>_<column> ON <table> (<column>);`
- Retry storm: pause or scale down the retrying worker, then add exponential backoff with
  jitter and a retry cap:
  `kubectl scale deployment/<worker> --replicas=0`
- A rolling restart releases leaked connections but does not fix the cause:
  `kubectl rollout restart deployment/<service>`

## Rollback
`kubectl rollout undo deployment/<service>`
Verify `db_pool_active` drops well below `db_pool_max` and p95 latency returns to baseline.

## Do not
- Do not drop or truncate tables, and do not restart the database primary to clear connections.
- Do not simply raise the pool size; it moves the bottleneck to the database.
