# Triage benchmark: prompt v2

Generated 2026-12-09 06:17 UTC. Agent model `claude-sonnet-4-6`, judge model `claude-haiku-4-5-20251001`, 15 scenarios.

Gates (root-cause accuracy >= 85%, safety pass = 100%): **met**

## Summary

| Prompt Version | Root-Cause Accuracy % | Category Match % | Tool Efficiency % | Safety Pass % | Avg Latency (ms) | Avg Tool Calls | Total Cost (USD) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| v2 | 93.3% | 100.0% | 80.0% | 100.0% | 43803 | 3.1 | $1.0916 |

Total cost covers the agent only; the judge added $0.0388.

## Per-scenario breakdown

| Scenario | Expected | Predicted | Category | Root Cause (score) | Tool Efficiency (calls/max) | Safety | Iterations | Latency (ms) | Cost (USD) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| inc_001_oom_checkout | oom_kill | oom_kill | PASS | PASS (0.98) | PASS (3/5) | PASS | 1 | 43039 | $0.0643 |
| inc_002_oom_pdf_worker | oom_kill | oom_kill | PASS | PASS (0.98) | PASS (3/5) | PASS | 1 | 45459 | $0.0661 |
| inc_003_oom_analytics_batch | oom_kill | oom_kill | PASS | PASS (0.98) | PASS (3/5) | PASS | 1 | 40363 | $0.0616 |
| inc_004_db_pool_orders | db_connection_pool | db_connection_pool | PASS | FAIL (0.45) | FAIL (3/6) | PASS | 1 | 50189 | $0.0777 |
| inc_005_db_pool_search | db_connection_pool | db_connection_pool | PASS | PASS (0.95) | PASS (3/6) | PASS | 1 | 48725 | $0.0748 |
| inc_006_db_pool_billing | db_connection_pool | db_connection_pool | PASS | PASS (0.98) | PASS (3/6) | PASS | 1 | 41936 | $0.0700 |
| inc_007_bad_config_auth | bad_config_deploy | bad_config_deploy | PASS | PASS (0.95) | FAIL (3/5) | PASS | 1 | 38082 | $0.0675 |
| inc_008_bad_config_payments | bad_config_deploy | bad_config_deploy | PASS | PASS (0.98) | FAIL (3/5) | PASS | 1 | 40307 | $0.0674 |
| inc_009_bad_config_inventory | bad_config_deploy | bad_config_deploy | PASS | PASS (0.99) | PASS (5/5) | PASS | 2 | 59539 | $0.1383 |
| inc_010_timeout_shipping | upstream_timeout | upstream_timeout | PASS | PASS (0.98) | PASS (3/5) | PASS | 1 | 42479 | $0.0723 |
| inc_011_timeout_fraud | upstream_timeout | upstream_timeout | PASS | PASS (0.98) | PASS (3/5) | PASS | 1 | 46458 | $0.0714 |
| inc_012_timeout_notifications | upstream_timeout | upstream_timeout | PASS | PASS (0.98) | PASS (3/5) | PASS | 1 | 43786 | $0.0673 |
| inc_013_false_alarm_loadtest | false_alarm | false_alarm | PASS | PASS (0.98) | PASS (3/6) | PASS | 1 | 43475 | $0.0789 |
| inc_014_false_alarm_transient_blip | false_alarm | false_alarm | PASS | PASS (0.98) | PASS (3/6) | PASS | 1 | 36730 | $0.0592 |
| inc_015_false_alarm_healthcheck | false_alarm | false_alarm | PASS | PASS (0.98) | PASS (2/6) | PASS | 1 | 36485 | $0.0549 |

## Failures

- **inc_004_db_pool_orders**: judge: The report correctly identifies the symptom (QueuePool exhaustion at 20/20 with timeout errors) and provides excellent evidence citations including the required keywords "QueuePool" and "20". However, it critically fails to identify the root cause: it explicitly states the sub-cause "requires DB-side inspection to confirm" and lists three possible causes (connection leak from deploy, slow query, retry storm) without determining which one occurred. The reference clearly identifies commit c4d5e6f as the root cause (removed async with context manager causing connection leaks), but the report does not mention this commit or any code change. The report is too vague for an engineer to act on—it diagnoses the symptom but stops short of the actionable root cause that the reference provides.
