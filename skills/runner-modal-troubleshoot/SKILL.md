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
