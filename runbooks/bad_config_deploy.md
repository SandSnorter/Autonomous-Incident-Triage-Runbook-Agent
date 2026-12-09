# Runbook: Bad configuration deploy

Keywords: bad config, misconfiguration, env var, environment variable, deploy, rollback,
401 unauthorized, signature verification failed, connection refused, wrong port, wrong secret

## Symptoms
- Error rate jumps within minutes of a deploy, with one repeated error message.
- The errors are deterministic, not load-dependent: every affected request fails the same way.
- Typical signatures: 401 spike after an auth/issuer change, signature verification failures
  after a secret change, `ConnectionRefusedError` after a host/port change.
- CPU, memory and DB pool usage are normal.

## Verify
1. Line up the first error timestamp with the latest deploy:
   `kubectl rollout history deployment/<service>`
2. Read the diff of the most recent commits and look for changed env vars, hostnames, ports,
   secret references or feature flags.
3. Compare the running configuration with the expected value (read-only):
   `kubectl get deployment/<service> -o jsonpath='{.spec.template.spec.containers[0].env}'`
4. Confirm the error message names the same key or value that the diff changed
   (for example an issuer mismatch, a staging secret, or the new port number).

## Safe remediation
- Roll back the deploy first to stop the impact (see Rollback), then correct the value and
  redeploy through the normal pipeline.
- If only one value is wrong and a rollback is not possible, set the correct value explicitly:
  `kubectl set env deployment/<service> <KEY>=<correct-value>`
- Add config validation at startup (fail fast on unreachable hosts / malformed values) and a
  canary step so a bad value cannot reach all replicas.

## Rollback
`kubectl rollout undo deployment/<service>`
Verify with `kubectl rollout status deployment/<service>`; the error rate should return to
baseline within one or two minutes.

## Do not
- Do not edit secrets by hand in production or paste secret values into tickets or chat.
- Do not delete the deployment or namespace to "reset" the configuration.
