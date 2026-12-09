# Runbook: Upstream / third-party dependency timeout

Keywords: upstream timeout, downstream, third-party API, ReadTimeout, 504 Gateway Timeout,
latency, DNS resolution, circuit breaker, dependency degraded, SMTP relay

## Symptoms
- p95 latency sits at the client timeout value (for example exactly 5s) for calls to one dependency.
- Logs show `ReadTimeout`, `504 Gateway Timeout`, or DNS failures naming an external host.
- Only endpoints that call that dependency fail; the rest of the service is healthy.
- No recent deploy of this service explains the change; CPU, memory and DB pool are normal.

## Verify
1. Identify the failing dependency and its latency/error rate from logs and metrics.
2. Check the provider's status page and measure it directly (read-only):
   `curl -s -o /dev/null -w "%{http_code} %{time_total}s\n" https://<upstream-host>/health`
3. For name-resolution problems, time the lookup:
   `dig +stats <upstream-host>`
4. Rule out our side: no deploy in the window, no change to timeout or retry settings.

## Safe remediation
- Open the circuit breaker / enable the fallback path so requests fail fast instead of
  holding workers for the full timeout (cached quotes, manual-review queue, deferred send).
- Make sure retries use exponential backoff with jitter and a low cap, so we do not amplify
  the upstream outage.
- Queue non-urgent work (emails, webhooks) for later delivery rather than dropping it.
- Open a ticket with the provider and attach timestamps, request IDs and latency figures.
- For DNS stalls: fail over to the secondary resolver or relay endpoint, and cache lookups.

## Rollback
No rollback of this service applies: the fault is external. Revert only the mitigation
flags once the upstream recovers:
`kubectl set env deployment/<service> <UPSTREAM>_FALLBACK_ENABLED=false`

## Do not
- Do not raise client timeouts during the incident; it ties up more workers and spreads the outage.
- Do not restart the service repeatedly; it does not fix an external dependency.
