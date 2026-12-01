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
from runner_modal.meta import JOB_DEPS

ENV = "github-runners"

app = modal.App("runner-modal-netspot")
github = modal.Secret.from_name(
    "github-token", required_keys=["GITHUB_TOKEN"], environment_name=ENV
)
webhook = modal.Secret.from_name(
    "github-webhook", required_keys=["WEBHOOK_SECRET"], environment_name=ENV
)

# setup-python's downloadable Linux toolchains are built for Ubuntu.
job_image = Runner.install_actions_runner(
    modal.Image.from_registry("ubuntu:24.04", add_python="3.12")
    .env(
        {
            "DEBIAN_FRONTEND": "noninteractive",
            "RUNNER_ALLOW_RUNASROOT": "1",
            "RUNNER_TOOL_CACHE": "/opt/hostedtoolcache",
        }
    )
    .apt_install(
        "curl",
        "ca-certificates",
        "git",
        "libicu-dev",
        "libssl3t64",
        "liblttng-ust1t64",
        "tar",
        "unzip",
        "zip",
        "jq",
        # Runtime dependencies of setup-python's Ubuntu CPython extensions.
        "libsqlite3-0",
        "libffi8",
        "libbz2-1.0",
        "liblzma5",
        "zlib1g",
        "libreadline8t64",
        "libncursesw6",
        "libgdbm6t64",
        "libgdbm-compat4t64",
        "libuuid1",
        "libexpat1",
    )
    .uv_pip_install(*JOB_DEPS)
    .add_local_python_source("runner_modal", copy=True)
)

Runner.create(
    app=app,
    job_image=job_image,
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
