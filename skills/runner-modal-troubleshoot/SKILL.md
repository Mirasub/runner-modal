---
name: runner-modal-troubleshoot
description: >-
  Diagnoses runner-modal failures (webhook 401/204/503, admit misses,
  jobs queued forever). Use when a self-hosted Modal Actions job never
  starts or the webhook ignores a delivery. Not for generic Actions
  debugging.
---

# Troubleshooting runner-modal

| Symptom | Check |
|---------|--------|
| HTTP 401 | Webhook secret ≠ Modal `WEBHOOK_SECRET` |
| HTTP 204 + `X-Runner-Modal-Reason` | Admit miss (below) |
| HTTP 503 | Delivery in progress or FunctionCall binding failed; inspect webhook/launcher logs, not capacity |
| Queued forever | Sandbox logs; `GET /health`; Function URL, not a Server |
| Matrix collision | Two legs share the same pin |
| Webhook never hits Modal | Events ≠ **Workflow jobs**; URL missing `/github` |

Admit reasons: `repository_mismatch`, `missing_self_hosted`,
`label_mismatch`. `None` means admitted.

```bash
curl -sS "$URL/health"
```

Webhook Function mounts only `WEBHOOK_SECRET`; launcher Function alone holds
`GITHUB_TOKEN` (PAT: Administration read/write and Actions read). The webhook
returns HTTP 202 with launcher FunctionCall ID after HMAC, admission, claim,
and spawn. Launcher uses the native queue; `max_containers=max_concurrent`
is a hard cap for launcher-managed jobs only. Direct `Job.create` bypasses it;
`has_capacity` is only soft reporting.

Webhook/launcher logs: `modal app logs <app-name>`. JIT / boot: Sandbox logs.
Cancellation returns HTTP 204 without stopping a launcher or Sandbox; GitHub
handles the assigned job. The launcher checks a bounded set of queued and
in-progress repository runs for matching queued jobs before minting JIT. It
retries empty demand within a 45-second window. Check `modal app logs` for
`Skipping launch` (no matching jobs) or `Launching runner` (demand found). A runner
that loses the assignment race can stay idle until its Sandbox timeout.
JIT config is passed by stdin but visible in runner argv; infrastructure hard
crashes can escape cleanup. GitHub jobs may queue up to 24 hours and are not
automatically redelivered after expiry. First consumer Mirasub
(`Netspot_Services`) defaults to `max_concurrent=2`, `cpu=2`, `memory=4096`,
CPU only. Do not switch the webhook to a Modal Server to “fix” 503.

If submission or binding failed and a delivery stays busy, check Modal and
GitHub before rerunning the workflow. The delivery is intentionally not
reclaimed after an ambiguous submission, to avoid launching it twice.

## Isolated reconciler live check

1. Create a disposable GitHub repository, repo-scoped PAT (Actions read and
   Administration read/write), webhook secret, and separate Modal App and pool.
   Copy `examples/basic/app.py`; use only the disposable repository, distinct
   App/pool/secret names, labels `self-hosted`, `modal`, `reconcile-proof`, and
   `max_concurrent=2`. Deploy it in a test environment. Do not reuse the
   Netspot App, repository, secrets, webhook, or runner labels.
2. Commit `.github/workflows/proof.yml` with the following content:

   ```yaml
   name: Reconcile proof
   on:
     workflow_dispatch:
       inputs:
         jobs:
           description: JSON job IDs
           default: '[1]'
   jobs:
     proof:
       strategy:
         fail-fast: false
         matrix:
           id: ${{ fromJSON(inputs.jobs) }}
       runs-on: [self-hosted, modal, reconcile-proof]
       steps:
         - run: sleep 60
   ```

3. Leave the test webhook unconfigured; dispatch with
   `gh workflow run proof.yml -R OWNER/REPO -f 'jobs=[1]'`. This drops the
   delivery without changing the App or adding a product hook. Watch
   `modal app logs APP --env TEST_ENV`: the first scan observing the job should
   report `queued=1 aged=0 launched=0`; the next scan (one interval later)
   should report `aged=1 launched=1`. Verify the GitHub job then completes.
4. Configure a JSON `workflow_job` webhook for the test App URL and test secret.
   After the first run and its launcher finish, dispatch with
   `gh workflow run proof.yml -R OWNER/REPO -f 'jobs=[1,2,3,4,5,6,7,8,9,10,11,12,13]'`.
   Verify successful webhook deliveries, that no reconcile pass launches a
   runner for the burst, no more than two launcher-managed Sandboxes are live
   simultaneously, and all 13 jobs finish. Inspect launcher calls and Sandbox
   history in the Modal dashboard alongside the reconcile logs.
5. Stop the test App, remove the disposable webhook/Modal resources, and revoke
   the disposable PAT.
