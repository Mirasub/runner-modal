# Changelog

## Unreleased

- Recover missed launches with a three-minute reconciler for aged, unassigned queued jobs; it submits through the existing launcher cap.

- Include Ubuntu runtime libraries for headless `actions/setup-python` CPython builds in the Netspot job image.
- Recheck empty launcher demand to tolerate GitHub listing lag, and log when the launcher proceeds or skips.

- `Runner.create(job_image=...)` accepts a custom Job recipe and publishes it as `{name}-job` instead of building the default recipe.
- Netspot Jobs use Ubuntu 24.04 with `jq` and a writable tool-cache location for `actions/setup-python`.

## 0.1.0

### Breaking

- Control plane is a Function `@modal.asgi_app` (not Modal Server). URL host is `*.modal.run`.
- `Runner.create` uses `region=` (not `compute_region=`). Meta field `webhook_function` replaces `server_name`.
- `Runner.create` requires `webhook_secret`, non-empty `repositories` and `labels`; launcher `GITHUB_TOKEN` is configured separately.
- `cpu` / `memory` / `gpu` on `Runner.create` are Job Sandbox defaults (not control-plane resources).
- Default `min_containers=0`, `buffer_containers=1`, `cache=False`.
- Images install runtime deps from PyPI and bake local `runner_modal` (`add_local_python_source`).
- Webhook mounts only `WEBHOOK_SECRET`; launcher alone mounts `GITHUB_TOKEN`. Direct `Runner.Job.create` takes a single-use `jit_config` over stdin, not a GitHub token.
- Module `api` / `server` → `webhook`. Removed `StageClock` / `runner_modal.profile`.
- Job Sandbox entrypoint module is `runner_modal.entrypoint` (`python -m runner_modal.entrypoint`).
- `Runner.Job.wait()` matches unbounded `Sandbox.wait` (no `timeout=`).
- `DeliveryStore.claim` / `bind` replace earlier claim/bind helpers.
- `admit_reason` is the admission API (`None` when admitted).
- `Runner.objects.create` requires non-empty `repositories` (`owner/repo`).
- `Runner.Job.create` rejects jobs that fail admission.
- Removed unused public `JobTimeoutError`.

### Added

- Delivery claim/bind before accept; webhook outcome headers and `/health`.
- `Runner.admit_reason` for fail-loud admission.
- `Runner.objects.delete` also removes `{name}-runner-deliveries`.
- Consumer kits: `examples/basic/`, `examples/gpu/`.
- GitHub Release workflow on `v*` tags (source dist; not PyPI).
- `SECURITY.md`, `CONTRIBUTING.md`
- Stateful delivery claim/bind/release tests.

### Changed

- Fork launcher model: webhook validates HMAC/admission, claims delivery, and starts a launcher Function call (HTTP 202 with FunctionCall ID). The native queue's `max_containers=max_concurrent` is a hard cap for launcher-managed jobs only; direct `Job.create` bypasses it. `has_capacity` is soft reporting, and capacity does not return 503.
- Launcher mints JIT config and passes it to `Job.create` through stdin. The launcher checks bounded repository demand for matching queued jobs before minting JIT. Cancellation returns HTTP 204 without stopping any launch or Sandbox. An unassigned runner can idle until the Sandbox timeout. JIT is visible in runner argv, and infrastructure hard crashes can escape cleanup. GitHub queues self-hosted jobs for up to 24 hours and does not automatically redeliver failed webhooks.
- First consumer Mirasub (`Netspot_Services`) defaults to `max_concurrent=2`, `cpu=2`, `memory=4096`, CPU only.
- Stale delivery reclaim overwrites in place (no delete-then-put).
- Maintainer CI App lives at `scripts/ci_app.py` (not under `examples/`).
- Install pin is `git+…@v0.1.0` (`PACKAGE_SPEC`).
- CI and Release workflows run on GitHub-hosted `ubuntu-latest` (not self-hosted dogfood runners).
