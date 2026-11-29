---
name: runner-modal-deploy
description: >-
  Deploys runner-modal GitHub Actions self-hosted runner pools on Modal
  Sandboxes. Use when creating Modal Secrets, writing Runner.create apps,
  running modal deploy, registering GitHub workflow_job webhooks, or
  tearing down a pool. Not for hosted ubuntu-latest or generic Modal Apps.
---

# Deploying runner-modal

Operator-deployed webhook Function + one Job Sandbox per `workflow_job`.
Not a managed service. Human DX: `README.md`. Trust: `SECURITY.md`.

Copy `examples/basic/app.py` (CPU) or `examples/gpu/app.py` (GPU). Do not
invent a second resource profile on the same App.

## Rules

- Pin with `uv add git+https://github.com/modal-projects/runner-modal.git@v0.1.0`.
  Deploy from a checkout so Images can `add_local_python_source("runner_modal")`.
- Separate secrets: `github-webhook` (`WEBHOOK_SECRET`, webhook Function only)
  and `github-token` (`GITHUB_TOKEN`, launcher Function only). Give the PAT
  Administration read/write and Actions read on allowlisted repos. The webhook
  does HMAC, admission, claim, and launcher spawn; it returns HTTP 202 with
  the launcher FunctionCall ID.
- One `Runner.create` per `modal.App` = one resource profile. GPU is a
  separate App. `repositories` required. Labels must include `self-hosted`.
- `cpu` / `memory` / `gpu` are Job defaults, not webhook Function size.
- Launcher jobs use the native Function queue with
  `max_containers=max_concurrent` as a hard cap; direct `Job.create` bypasses
  it. `has_capacity` is soft reporting only. Capacity does not cause HTTP 503.
- Do not use a Modal Server for the webhook (503 on zero→one). Inputs queue.
- Redeploy overwrites Runner meta (last deploy wins).

```bash
modal secret create github-token GITHUB_TOKEN=ghp_xxx
modal secret create github-webhook WEBHOOK_SECRET=$(openssl rand -hex 32)
modal deploy examples/basic/app.py
```

Webhook: `{Runner.from_name("ci").url}/github`, `application/json`,
**Workflow jobs** only, same `WEBHOOK_SECRET`. One webhook per pool.

```bash
curl -sS "$URL/health"
```

Teardown: `Runner.objects.delete(name)`, then `modal app stop` and remove
the GitHub webhook. JIT runner rows exist only while a Job runs.

Direct `Runner.Job.create` accepts a single-use `jit_config` via stdin and
needs no GitHub token. Launcher-managed jobs mint JIT with their token and
pass it via stdin after a bounded check for matching queued jobs in the
repository. Cancellation returns HTTP 204 without stopping launches or Sandboxes.
An unassigned runner can idle until its Sandbox timeout. JIT appears in runner argv; infrastructure
hard crashes can escape cleanup. GitHub queues jobs for up to 24 hours and
does not automatically redeliver after expiry.

First consumer Mirasub (`Netspot_Services`) defaults to `max_concurrent=2`,
`cpu=2`, `memory=4096`, CPU only.
