# runner-modal

Self-hosted [GitHub Actions](https://docs.github.com/en/actions) runners on [Modal](https://modal.com) Sandboxes.

You deploy your own Modal App and Secrets. This is not a managed multi-tenant service.

## Install

Python >= 3.12, a Modal account (`modal setup`), and repo admin on GitHub.

```bash
uv add git+https://github.com/modal-projects/runner-modal.git@v0.1.0
```

Deploy from a checkout (or editable install) so Image builds can
`add_local_python_source("runner_modal")`. PyPI is not set up yet.

## Agent skills

Install all integrator skills for Cursor, Claude Code, and
[other agents](https://skills.sh):

```bash
npx skills add modal-projects/runner-modal --all
npx skills add modal-projects/runner-modal --all -g
```

Project (`--all`) writes into the current repo. `-g` installs the same set
into your user skill directories.

| Skill | When |
|-------|------|
| `runner-modal-deploy` | Secrets, `Runner.create`, webhook, teardown |
| `runner-modal-workflows` | `runs-on`, unique pins, hosted vs Modal |
| `runner-modal-images` | `{name}-job`, GPU, `vm_runtime`, `/cache` |
| `runner-modal-troubleshoot` | 401 / 204 / 503, admit, queued forever |

## Quick start

### 1. Secrets

```bash
modal secret create github-token GITHUB_TOKEN=ghp_xxx
modal secret create github-webhook WEBHOOK_SECRET=$(openssl rand -hex 32)
```

The webhook Function mounts only `WEBHOOK_SECRET`. A separate launcher
Function mounts `GITHUB_TOKEN` and mints the JIT config. Use a PAT with
Administration read/write and Actions read on the allowlisted repos. Only the
launcher and scheduled reconciler mount the token; neither the webhook nor the
workflow Sandbox receives it.

### 2. Deploy

Copy [`examples/basic/app.py`](examples/basic/app.py), set
`repositories=["YOUR_ORG/YOUR_REPO"]`, then:

```bash
modal deploy examples/basic/app.py
```

One `Runner.create` per App = one resource profile. Redeploy overwrites Runner
meta (last deploy wins).

### 3. Webhook

```python
from runner_modal import Runner
print(Runner.from_name("ci").url)  # None until deployed
```

| Field | Value |
|-------|--------|
| Payload URL | `{url}/github` |
| Content type | `application/json` |
| Secret | same as `WEBHOOK_SECRET` |
| Events | **Workflow jobs** only |

### 4. Workflow

Copy [`examples/basic/workflow.yml`](examples/basic/workflow.yml) into
`.github/workflows/`. Labels must match `Runner.create(labels=…)`. Keep the
unique `job-${{ github.run_id }}-${{ github.job }}` pin.

## Examples

| Kit | When |
|-----|------|
| [`examples/basic/`](examples/basic/) | Standard CI |
| [`examples/gpu/`](examples/gpu/) | CUDA / ML (`gpu="T4"` Job defaults) |

GPU pool = separate App. Docker-in-CI:
`experimental_options={"vm_runtime": True}` on `Runner.create` (no GPU).
`cpu` / `memory` / `gpu` are **Job** Sandbox defaults; the webhook Function
stays small (`buffer_containers=1` by default).

## Troubleshooting

| Symptom | Check |
|---------|--------|
| HTTP 401 | Webhook secret ≠ Modal `WEBHOOK_SECRET` |
| HTTP 204 + `X-Runner-Modal-Reason` | Admit miss: allowlist, labels, missing `self-hosted` |
| HTTP 503 | Delivery already in progress or FunctionCall ID binding failed; not capacity |
| Job queued forever | Sandbox logs (JIT / boot); `GET /health`; Function `*.modal.run` URL |

## How it works

```text
GitHub workflow_job
  → webhook (Function + asgi_app; WEBHOOK_SECRET only)
  → HMAC, admission, claim delivery
  → launcher FunctionCall (HTTP 202 + call ID; GITHUB_TOKEN only)
  → mint JIT → Job.create(jit_config=…) → Sandbox (JIT via stdin)
```

Launcher-managed jobs use the native Function queue with
`max_containers=max_concurrent` as a hard cap. It does not limit direct
`Job.create`, and `has_capacity` is only soft reporting. Capacity does not
produce HTTP 503. Before minting JIT, the launcher does a bounded scan for any
matching queued job in the repository, including jobs in in-progress runs.
On an empty result, it retries with 5, 10, and 20 second delays, starting no
new checks after the 45-second retry window. See the launcher logs for the
launch or skip decision. The Netspot Ubuntu image includes the runtime libraries
for headless `actions/setup-python` CPython builds (including SQLite); Tk is not installed.
Cancellation events return HTTP 204 without stopping launches or Sandboxes:
GitHub handles cancellation of the assigned job. A runner can still lose the
assignment race and sit idle until its Sandbox times out.
The runner receives JIT config in argv, and an
infrastructure hard crash can escape cleanup. GitHub may queue a job for up to
24 hours; GitHub does not automatically redeliver it afterward.

`Runner.create` registers a reconciler every three minutes. It looks for admitted
jobs still queued without a runner at least 90 seconds after GitHub's job
`created_at`. Jobs without that timestamp are not recovered. It estimates spare coverage as
launcher backlog plus the larger of running inputs and live pool Sandboxes,
less Sandboxes assigned to matching jobs. It defers when all configured slots
are accounted for, and spawns only the estimated shortfall through `launch`.
These are bounded GitHub scans and separate Modal snapshots, not a reservation.
A webhook can race to submit another call, but the unique live Sandbox name
prevents two live Sandboxes for the same trigger. Reconcile attempts recheck the
specific job before minting JIT. Only the launcher mints JIT. It checks the
Sandbox name first, but a concurrent create can still leave an unused GitHub
JIT registration; the losing call does not delete runners by name. Each scan logs `queued`, `aged`, `covered` and
`launched`. See the [isolated live check](skills/runner-modal-troubleshoot/SKILL.md#isolated-reconciler-live-check).

The first consumer, Mirasub (`Netspot_Services`), uses defaults
`max_concurrent=2`, `cpu=2`, `memory=4096`, CPU only. See [SECURITY.md](SECURITY.md).

Netspot uses an Ubuntu 24.04 Job image for `actions/setup-python` and includes
`jq`, Node.js 22.24.0 (with npm), GitHub CLI 2.108.0, uv 0.14.0, and
pi 1.6.0 on the default PATH. Workflow setup actions can still select their
own tool versions. To customize a pool's Job image, pass
`Runner.create(job_image=...)`;
Runner publishes the recipe as `{name}-job`. This is separate from `image=`,
which sets the webhook Function image. The Job recipe must install `JOB_DEPS`,
bake in the `runner_modal` source, set `RUNNER_ALLOW_RUNASROOT=1`, and install
the Actions runner with `Runner.install_actions_runner`.

## Imperative jobs

```python
# Create/mint this single-use JIT config separately; direct Job.create needs
# no GitHub token.
single_use_jit_config = "..."
job = Runner.Job.create(
    runner,
    repository="YOUR_ORG/YOUR_REPO",
    labels=["self-hosted", "modal", "ci", "job-1"],
    jit_config=single_use_jit_config,
)
job.wait()
```

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[Apache License 2.0](LICENSE)
