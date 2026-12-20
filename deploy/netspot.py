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
        "xz-utils",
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
    .run_commands(
        # Modal writes each command as one Dockerfile RUN instruction.
        " && ".join(
            line.strip()
            for line in """set -eu
        workdir=$(mktemp -d)
        trap 'rm -rf "$workdir"' EXIT
        cd "$workdir"

        # https://nodejs.org/dist/v22.24.0/SHASUMS256.txt
        node=node-v22.24.0-linux-x64
        curl -fsSLO "https://nodejs.org/dist/v22.24.0/$node.tar.xz"
        checksum=d97f6cf3dcda8aac8401ffc168b0e6b6debb387a10816752e40e4bc88de33fa2
        echo "$checksum  $node.tar.xz" | sha256sum -c -
        tar --no-same-owner -xJf "$node.tar.xz" --strip-components=1 -C /usr/local

        # https://github.com/cli/cli/releases/download/v2.108.0/gh_2.108.0_checksums.txt
        gh=gh_2.108.0_linux_amd64
        curl -fsSLO "https://github.com/cli/cli/releases/download/v2.108.0/$gh.tar.gz"
        checksum=09e70fd99387e52be0194131aafbac111d3404970ccc0a936f77654bba5f691e
        echo "$checksum  $gh.tar.gz" | sha256sum -c -
        tar --no-same-owner -xzf "$gh.tar.gz" "$gh/bin/gh"
        install -m 0755 "$gh/bin/gh" /usr/local/bin/gh

        # https://github.com/astral-sh/uv/releases/download/0.14.0/uv-x86_64-unknown-linux-gnu.tar.gz.sha256
        uv=uv-x86_64-unknown-linux-gnu
        curl -fsSLO "https://github.com/astral-sh/uv/releases/download/0.14.0/$uv.tar.gz"
        checksum=5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9
        echo "$checksum  $uv.tar.gz" | sha256sum -c -
        tar --no-same-owner -xzf "$uv.tar.gz" "$uv/uv"
        install -m 0755 "$uv/uv" /usr/local/bin/uv

        pi_package=@earendil-works/pi-coding-agent@1.6.0
        npm install -g --ignore-scripts --prefix /usr/local "$pi_package"
        node --version
        gh --version
        uv --version
        pi --version
        """.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        )
    )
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
