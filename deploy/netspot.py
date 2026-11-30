"""Mirasub runner pool for Mirasub/Netspot_Services (fork deployment).

  modal deploy deploy/netspot.py --env github-runners

Secrets (environment ``github-runners``):
  github-token    GITHUB_TOKEN    fine-grained PAT, Netspot_Services only:
                                  Administration read/write + Actions read
  github-webhook  WEBHOOK_SECRET  shared with the repo webhook (workflow_job only)

Webhook URL: {Runner.from_name("netspot", environment_name=ENV).url}/github
Workflows opt in with ``runs-on: [self-hosted, modal]``.
"""

from __future__ import annotations

import modal

from runner_modal import Runner

ENV = "github-runners"

app = modal.App("runner-modal-netspot")
github = modal.Secret.from_name(
    "github-token", required_keys=["GITHUB_TOKEN"], environment_name=ENV
)
webhook = modal.Secret.from_name(
    "github-webhook", required_keys=["WEBHOOK_SECRET"], environment_name=ENV
)

Runner.create(
    app=app,
    name="netspot",
    github_secret=github,
    webhook_secret=webhook,
    repositories=["Mirasub/Netspot_Services"],
    labels=["self-hosted", "modal"],
    cpu=2.0,
    memory=4096,
    max_concurrent=2,
    min_containers=0,
    environment_name=ENV,
)
