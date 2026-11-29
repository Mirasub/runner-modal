# Security

`runner-modal` is an **operator-deployed** library. You run it in your Modal workspace with your GitHub credentials. It is not a managed multi-tenant service and does not provide multi-tenant isolation across Modal workspaces or GitHub orgs; you operate one deployment in your account.

## Trust model

| Signal | What it proves | What it does not prove |
|--------|----------------|------------------------|
| HMAC (`WEBHOOK_SECRET`) | Request holder knows the webhook secret (normally GitHub) | That a repository is allowed to spend your Modal account |
| `repositories` allowlist | Repo is explicitly permitted | Workflow code is trusted |
| Label match (`pool ⊆ runs-on`) | Job targeted this pool | Soft capacity will not overshoot |

Admission is fail-closed: repository must be in `repositories`, pool labels must match, and `self-hosted` must be present. Ignored deliveries return HTTP 204 with `X-Runner-Modal-Reason`.

## Job resources

`cpu` / `memory` / `gpu` on `Runner.create` are default **Job** Sandbox resources. The webhook Function does not take those knobs. One Runner = one resource profile.

## Secrets

Use separate named Modal Secrets:

1. **`webhook_secret`** — `WEBHOOK_SECRET` only — mounted on the webhook Function
2. **`github_secret`** — `GITHUB_TOKEN` only — mounted on the launcher Function

The webhook verifies HMAC, performs admission, claims the delivery, and starts
a launcher call; it does not hold the GitHub credential. The launcher mints JIT
configuration and sends it to the Sandbox over stdin. Use a PAT with
Administration read/write and Actions read on the allowlisted repos. Never
mount either secret in workflow Sandboxes. Direct `Job.create` takes a
single-use `jit_config` via stdin and requires no GitHub token.

## Public webhook URL

`Runner.create` registers a public `@modal.asgi_app` Function so GitHub can POST. Auth for `/github` is HMAC only. The webhook validates/admit/claims, then enqueues a launcher Function call and returns HTTP 202 with its FunctionCall ID. `GET /health` is public and reports name and concurrency counts. Launcher-managed jobs use the native Function queue; `max_containers=max_concurrent` is a hard cap for those launches only. Direct `Job.create` bypasses it. `has_capacity` is soft reporting, not a reservation, and capacity does not produce HTTP 503. GitHub can queue a self-hosted job for up to 24 hours and does not automatically redeliver failed webhooks.

## Shared `/cache`

`cache=True` mounts one Volume at `/cache` for all jobs in the pool. Same-pool jobs can read/write each other’s cache. Default is `cache=False`. This is not the GitHub Actions `actions/cache` service.

## Capacity and cancellation

The launcher Function's native `max_containers=max_concurrent` limits
launcher-managed jobs; direct `Job.create` is not subject to that cap.
`has_capacity` is a soft list-based report only and is not a reservation.
The launcher checks for matching queued jobs across a bounded set of repository
runs before minting JIT. Cancellation is handled by GitHub; the webhook does not
cancel a launcher or terminate a Sandbox by triggering job ID. A runner that
gets no assignment can remain idle until its Sandbox timeout. An infrastructure
hard crash can escape cleanup.

JIT config is sent to the runner via stdin, but the runner process receives it
in argv (`--jitconfig`); treat process-level argv/log access as sensitive.

## Delivery bind

The webhook claims the delivery before launching and returns HTTP 202 with the launcher FunctionCall ID. Claims are not a guarantee of GitHub redelivery: queued jobs can expire after 24 hours, and GitHub does not automatically redeliver them. Redeploying `Runner.create` overwrites Runner meta (last deploy wins).

## Fork PRs and untrusted workflows

Self-hosted runners execute workflow steps with access to the Job environment. The launcher-held `GITHUB_TOKEN` is not mounted in the Job, but the runner receives its single-use JIT config in argv. Treat fork PRs and untrusted workflows as hostile. Prefer private repos, trusted branches, and unique `runs-on` pins (`job-${{ github.run_id }}-${{ github.job }}`).

First consumer Mirasub (`Netspot_Services`) uses `max_concurrent=2`, `cpu=2`,
`memory=4096`, CPU only.

## Reporting issues

Please use [GitHub Security Advisories](https://github.com/modal-projects/runner-modal/security/advisories/new) for this repository. Do not open public issues for undisclosed vulnerabilities.
