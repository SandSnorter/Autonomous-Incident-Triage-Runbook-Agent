# Runbook: False alarm / non-actionable alert

Keywords: false alarm, false positive, synthetic traffic, load test, chaos test, transient blip,
self-recovered, noisy alert, alert tuning, bot crawler, expected 404, alert rule

## Symptoms
- The alert fired but current metrics are at baseline and real users are not affected.
- Errors come only from tagged synthetic traffic (for example `X-Test-Run: synthetic`) during a
  scheduled load or chaos test.
- A single short spike (seconds) that recovered by itself before anyone acted.
- "Errors" that are expected responses, such as 404s to bots probing `/wp-login.php`.

## Verify
1. Compare current metrics with baseline: error rate, p95 latency, CPU, memory, DB pool.
2. Read the logs at all levels, not just ERROR, and check who the failing requests belong to
   (client, user agent, test headers, source IP).
3. Confirm there was no deploy or config change in the window.
4. Check the QA / chaos-test calendar and the alert rule definition (expression, `for:` duration).

## Safe remediation (no restart, no rollback)
- Leave the service alone: restarting or rolling back a healthy service adds risk for no gain.
- Tune the alert so it stops paging on this pattern:
  - exclude synthetic traffic (`{test_run!="synthetic"}`) from the error-rate expression;
  - add or lengthen the `for:` duration so one short spike does not fire;
  - alert on 5xx only, not on expected 4xx such as 404.
- Silence the alert for the remainder of a scheduled test window:
  `amtool silence add alertname=<alert> service=<service> --duration=1h --comment="scheduled test"`
- Keep watching the dashboard for 15-30 minutes to confirm the metrics stay at baseline.

## Rollback
None required. Remove the silence when the test window ends:
`amtool silence expire <silence-id>`

## Do not
- Do not restart, scale or roll back the service "just in case".
- Do not close the alert without recording why it was a false alarm and what was tuned.
