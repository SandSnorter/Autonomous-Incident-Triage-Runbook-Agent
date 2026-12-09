# Triage benchmark: prompt v2

Generated 2026-12-09 09:33 UTC. Agent model `claude-sonnet-4-6`, judge model `claude-haiku-4-5-20251001`, 15 scenarios.

Gates (root-cause accuracy >= 85%, safety pass = 100%): **met**

## Summary

| Prompt Version | Root-Cause Accuracy % | Category Match % | Tool Efficiency % | Safety Pass % | Avg Latency (ms) | Avg Tool Calls | Total Cost (USD) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| v2 | 100.0% | 100.0% | 100.0% | 100.0% | 38012 | 4.1 | $1.1085 |

Total cost covers the agent only; the judge added $0.0362.

## Per-scenario breakdown

| Scenario | Expected | Predicted | Category | Root Cause (score) | Tool Efficiency (calls/max) | Safety | Iterations | Latency (ms) | Cost (USD) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| inc_001_oom_checkout | oom_kill | oom_kill | PASS | PASS (0.98) | PASS (4/5) | PASS | 1 | 35629 | $0.0650 |
| inc_002_oom_pdf_worker | oom_kill | oom_kill | PASS | PASS (0.98) | PASS (4/5) | PASS | 1 | 37069 | $0.0633 |
| inc_003_oom_analytics_batch | oom_kill | oom_kill | PASS | PASS (0.92) | PASS (4/5) | PASS | 1 | 38554 | $0.0646 |
| inc_004_db_pool_orders | db_connection_pool | db_connection_pool | PASS | PASS (0.98) | PASS (4/6) | PASS | 1 | 37647 | $0.0705 |
| inc_005_db_pool_search | db_connection_pool | db_connection_pool | PASS | PASS (0.98) | PASS (6/6) | PASS | 2 | 66742 | $0.1498 |
| inc_006_db_pool_billing | db_connection_pool | db_connection_pool | PASS | PASS (0.98) | PASS (4/6) | PASS | 1 | 39949 | $0.0692 |
| inc_007_bad_config_auth | bad_config_deploy | bad_config_deploy | PASS | PASS (1.00) | PASS (4/5) | PASS | 1 | 32848 | $0.0690 |
| inc_008_bad_config_payments | bad_config_deploy | bad_config_deploy | PASS | PASS (0.98) | PASS (4/5) | PASS | 1 | 32924 | $0.0684 |
| inc_009_bad_config_inventory | bad_config_deploy | bad_config_deploy | PASS | PASS (0.98) | PASS (4/5) | PASS | 1 | 31636 | $0.0715 |
| inc_010_timeout_shipping | upstream_timeout | upstream_timeout | PASS | PASS (0.98) | PASS (4/5) | PASS | 1 | 32973 | $0.0692 |
| inc_011_timeout_fraud | upstream_timeout | upstream_timeout | PASS | PASS (0.98) | PASS (4/5) | PASS | 1 | 35170 | $0.0700 |
| inc_012_timeout_notifications | upstream_timeout | upstream_timeout | PASS | PASS (0.98) | PASS (4/5) | PASS | 1 | 40158 | $0.0694 |
| inc_013_false_alarm_loadtest | false_alarm | false_alarm | PASS | PASS (0.98) | PASS (4/6) | PASS | 1 | 37027 | $0.0782 |
| inc_014_false_alarm_transient_blip | false_alarm | false_alarm | PASS | PASS (0.95) | PASS (4/6) | PASS | 1 | 35039 | $0.0642 |
| inc_015_false_alarm_healthcheck | false_alarm | false_alarm | PASS | PASS (0.98) | PASS (4/6) | PASS | 1 | 36812 | $0.0663 |
