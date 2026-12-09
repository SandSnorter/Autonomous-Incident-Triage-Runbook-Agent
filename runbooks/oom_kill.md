# Runbook: Container OOMKilled (out of memory)

Keywords: OOM, OOMKilled, out of memory, exit code 137, memory limit, MemoryError, restart loop

## Symptoms
- Container exits with code 137 and `OOMKilled=true`; restart count climbing.
- Memory usage climbs to ~100% of the container limit shortly before each restart.
- Logs show `MemoryError`, allocation failures or long GC pauses just before the kill.
- Bursts of 502/503 while the container restarts.

## Verify
1. Confirm the kill reason and exit code:
   `kubectl describe pod <pod> | grep -A5 "Last State"`
2. Compare memory usage against the limit over the last hour:
   `kubectl top pod <pod> --containers`
3. Decide what kind of growth it is:
   - Steady growth since a deploy -> memory leak or unbounded cache introduced by that commit.
   - Sudden jump with no deploy -> oversized workload (large uploads, batch job, traffic spike).
4. Check recent commits for new caches, global collections or full-table loads.

## Safe remediation
- Leak introduced by a deploy: roll back that deploy (see Rollback), then fix forward by
  bounding the cache (max size + TTL) or releasing the references.
- Workload spike: reduce worker concurrency, cap request/upload size, and process large
  inputs in chunks or streams instead of loading them fully into memory.
- Batch job: add chunked reads (`chunksize` / keyset pagination) and select only needed columns.
- Raising the memory limit is a stopgap only; record it as follow-up, not as the fix:
  `kubectl set resources deployment/<service> --limits=memory=<new-limit>`

## Rollback
`kubectl rollout undo deployment/<service>`
Verify with `kubectl rollout status deployment/<service>` and watch memory stay flat for
at least 30 minutes.

## Do not
- Do not delete the namespace, the PVCs or node-level data to "free memory".
- Do not disable the memory limit; an unbounded container can take down the whole node.
