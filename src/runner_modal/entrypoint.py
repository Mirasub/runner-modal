"""Job Sandbox entrypoint — read JIT from stdin, run Actions runner.

``python -m runner_modal.entrypoint``

- stdin — single-use JIT config (required)
- ``RUNNER_JOB_SPEC`` — JSON ``JobSpec`` (required)
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError
from tenacity import (
    retry,
    retry_if_exception,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from runner_modal.exceptions import AuthError

JOB_SPEC_ENV = "RUNNER_JOB_SPEC"
ACTIONS_RUNNER = "/actions-runner/run.sh"


class JitResponse(BaseModel):
    """GitHub ``generate-jitconfig`` response body."""

    model_config = ConfigDict(frozen=True)

    encoded_jit_config: str


class JobStatus(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: str


retry_github = retry(
    retry=(
        retry_if_exception_type(httpx.TransportError)
        | retry_if_exception(
            lambda exc: (
                isinstance(exc, httpx.HTTPStatusError)
                and exc.response.status_code >= 500
            )
        )
    ),
    stop=stop_after_attempt(4),
    wait=wait_exponential(multiplier=1, min=1, max=8),
    reraise=True,
)


class JobSpec(BaseModel):
    """Non-secret inputs for ``python -m runner_modal.entrypoint``."""

    model_config = ConfigDict(frozen=True)

    repository: str
    labels: list[str]
    runner_group_id: int = 1
    runner_name: str
    github_enterprise_domain: str | None = None
    use_docker: bool = False

    def start(self, *, jit_config: str) -> None:
        if self.use_docker:
            self.boot_docker()
        os.execv(ACTIONS_RUNNER, [ACTIONS_RUNNER, "--jitconfig", jit_config])

    def boot_docker(self, *, attempts: int = 120) -> None:
        subprocess.Popen(
            ["dockerd", "-D"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        for _ in range(attempts):
            if (
                subprocess.run(
                    ["docker", "info"],
                    check=False,
                    capture_output=True,
                ).returncode
                == 0
            ):
                return
            time.sleep(1)
        raise RuntimeError("dockerd did not become ready")

    def mint_jitconfig(self, *, token: str) -> str:
        if not token:
            raise AuthError("token is required to mint JIT config")
        if not self.labels:
            raise ValueError("labels must be non-empty")

        return self.post_jitconfig(
            self.actions_url() + "/runners/generate-jitconfig",
            {
                "name": self.runner_name,
                "runner_group_id": self.runner_group_id,
                "labels": self.labels,
            },
            self.headers(token),
        )

    def actions_url(self) -> str:
        if self.repository.count("/") != 1:
            raise ValueError(
                f"repository must be 'owner/repo', got {self.repository!r}"
            )
        base = (
            f"https://{self.github_enterprise_domain}/api/v3"
            if self.github_enterprise_domain
            else "https://api.github.com"
        )
        return f"{base}/repos/{self.repository}/actions"

    @staticmethod
    def headers(token: str) -> dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "runner-modal",
        }

    @retry_github
    def is_queued(self, *, token: str, job_id: int) -> bool:
        if not token:
            raise AuthError("token is required to check job status")
        resp = httpx.get(
            f"{self.actions_url()}/jobs/{job_id}",
            headers=self.headers(token),
            timeout=30.0,
        )
        if resp.status_code in (401, 403):
            raise AuthError(f"get workflow job: HTTP {resp.status_code}")
        resp.raise_for_status()
        return JobStatus.model_validate(resp.json()).status == "queued"

    @retry_github
    def post_jitconfig(
        self, url: str, payload: dict[str, object], headers: dict[str, str]
    ) -> str:
        resp = httpx.post(url, json=payload, headers=headers, timeout=30.0)
        if resp.status_code in (401, 403):
            raise AuthError(f"generate-jitconfig: HTTP {resp.status_code}")
        if resp.status_code >= 500:
            resp.raise_for_status()
        if resp.status_code >= 400:
            raise ValueError(f"generate-jitconfig: HTTP {resp.status_code}")
        try:
            return JitResponse.model_validate(resp.json()).encoded_jit_config
        except ValidationError as e:
            raise ValueError("generate-jitconfig: missing encoded_jit_config") from e

    @classmethod
    def main(cls) -> None:
        try:
            raw = os.environ[JOB_SPEC_ENV]
        except KeyError as e:
            raise RuntimeError(f"{JOB_SPEC_ENV} is required") from e
        jit_config = sys.stdin.read().strip()
        if not jit_config:
            raise RuntimeError("JIT config is required on stdin")
        cls.model_validate_json(raw).start(jit_config=jit_config)


if __name__ == "__main__":
    JobSpec.main()
