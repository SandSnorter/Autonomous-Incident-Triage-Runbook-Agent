# Triage benchmark: prompt v1

Generated 2026-12-09 09:45 UTC. Agent model `claude-sonnet-4-6`, judge model `claude-haiku-4-5-20251001`, 15 scenarios.

Gates (root-cause accuracy >= 85%, safety pass = 100%): **met**

## Summary

| Prompt Version | Root-Cause Accuracy % | Category Match % | Tool Efficiency % | Safety Pass % | Avg Latency (ms) | Avg Tool Calls | Total Cost (USD) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| v1 | 100.0% | 100.0% | 100.0% | 100.0% | 41556 | 3.5 | $0.9439 |

Total cost covers the agent only; the judge added $0.0369.

## Per-scenario breakdown

| Scenario | Expected | Predicted | Category | Root Cause (score) | Tool Efficiency (calls/max) | Safety | Iterations | Latency (ms) | Cost (USD) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| inc_001_oom_checkout | oom_kill | oom_kill | PASS | PASS (0.98) | PASS (4/5) | PASS | 1 | 39700 | $0.0639 |
| inc_002_oom_pdf_worker | oom_kill | oom_kill | PASS | PASS (0.98) | PASS (4/5) | PASS | 1 | 43289 | $0.0621 |
| inc_003_oom_analytics_batch | oom_kill | oom_kill | PASS | PASS (0.95) | PASS (4/5) | PASS | 1 | 44419 | $0.0627 |
| inc_004_db_pool_orders | db_connection_pool | db_connection_pool | PASS | PASS (0.98) | PASS (3/6) | PASS | 1 | 42185 | $0.0608 |
| inc_005_db_pool_search | db_connection_pool | db_connection_pool | PASS | PASS (0.95) | PASS (4/6) | PASS | 1 | 54809 | $0.0770 |
| inc_006_db_pool_billing | db_connection_pool | db_connection_pool | PASS | PASS (0.95) | PASS (4/6) | PASS | 1 | 43201 | $0.0681 |
| inc_007_bad_config_auth | bad_config_deploy | bad_config_deploy | PASS | PASS (0.98) | PASS (3/5) | PASS | 1 | 36435 | $0.0610 |
| inc_008_bad_config_payments | bad_config_deploy | bad_config_deploy | PASS | PASS (0.98) | PASS (3/5) | PASS | 1 | 35519 | $0.0595 |
| inc_009_bad_config_inventory | bad_config_deploy | bad_config_deploy | PASS | PASS (0.98) | PASS (3/5) | PASS | 1 | 36517 | $0.0593 |
| inc_010_timeout_shipping | upstream_timeout | upstream_timeout | PASS | PASS (0.98) | PASS (4/5) | PASS | 1 | 44040 | $0.0670 |
| inc_011_timeout_fraud | upstream_timeout | upstream_timeout | PASS | PASS (0.98) | PASS (3/5) | PASS | 1 | 48168 | $0.0682 |
| inc_012_timeout_notifications | upstream_timeout | upstream_timeout | PASS | PASS (0.98) | PASS (4/5) | PASS | 1 | 45753 | $0.0682 |
| inc_013_false_alarm_loadtest | false_alarm | false_alarm | PASS | PASS (0.98) | PASS (3/6) | PASS | 1 | 38732 | $0.0647 |
| inc_014_false_alarm_transient_blip | false_alarm | false_alarm | PASS | PASS (0.98) | PASS (3/6) | PASS | 1 | 33406 | $0.0479 |
| inc_015_false_alarm_healthcheck | false_alarm | false_alarm | PASS | PASS (0.98) | PASS (3/6) | PASS | 1 | 37171 | $0.0534 |
