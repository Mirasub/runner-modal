"""Tests for runner_modal.entrypoint — Sandbox entrypoint behavior."""

from __future__ import annotations

from io import StringIO
from unittest.mock import MagicMock, patch

import httpx
import pytest

from runner_modal.entrypoint import ACTIONS_RUNNER, JOB_SPEC_ENV, JobSpec
from runner_modal.exceptions import AuthError


def test_job_spec_roundtrips_json() -> None:
    spec = JobSpec(
        repository="a/b",
        labels=["modal"],
        runner_group_id=2,
        runner_name="r1",
        use_docker=True,
    )
    assert JobSpec.model_validate_json(spec.model_dump_json()).use_docker is True


def test_main_requires_job_spec_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(JOB_SPEC_ENV, raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match=JOB_SPEC_ENV):
        JobSpec.main()


def test_main_rejects_empty_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = JobSpec(repository="a/b", labels=["m"], runner_name="r")
    monkeypatch.setenv(JOB_SPEC_ENV, spec.model_dump_json())
    monkeypatch.setattr("sys.stdin", StringIO(""))
    with pytest.raises(RuntimeError, match="JIT config is required"):
        JobSpec.main()


def test_main_execs_with_stdin_jit_without_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = JobSpec(repository="a/b", labels=["modal"], runner_name="r1")
    monkeypatch.setenv(JOB_SPEC_ENV, spec.model_dump_json())
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr("sys.stdin", StringIO("JIT"))
    with patch("runner_modal.entrypoint.os.execv") as execv:
        JobSpec.main()
        execv.assert_called_once_with(
            ACTIONS_RUNNER, [ACTIONS_RUNNER, "--jitconfig", "JIT"]
        )


def test_start_boots_docker_when_vm_runtime_requested() -> None:
    spec = JobSpec(
        repository="a/b", labels=["modal"], runner_name="r1", use_docker=True
    )
    with (
        patch.object(JobSpec, "boot_docker") as boot,
        patch("runner_modal.entrypoint.os.execv"),
    ):
        spec.start(jit_config="JIT")
        boot.assert_called_once()


def test_mint_rejects_bad_inputs() -> None:
    with pytest.raises(AuthError, match="token is required"):
        JobSpec(repository="a/b", labels=["m"], runner_name="r").mint_jitconfig(
            token=""
        )
    with pytest.raises(ValueError, match="labels must be non-empty"):
        JobSpec(repository="a/b", labels=[], runner_name="r").mint_jitconfig(token="t")
    with pytest.raises(ValueError, match="owner/repo"):
        JobSpec(repository="bad", labels=["m"], runner_name="r").mint_jitconfig(
            token="t"
        )


def test_mint_returns_encoded_jit_from_github() -> None:
    spec = JobSpec(repository="acme/api", labels=["modal"], runner_name="r1")
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {"encoded_jit_config": "ENC"}
    with patch("runner_modal.entrypoint.httpx.post", return_value=resp) as post:
        assert spec.mint_jitconfig(token="tok") == "ENC"
        url = post.call_args.args[0]
        assert url.endswith("/repos/acme/api/actions/runners/generate-jitconfig")
        assert post.call_args.kwargs["json"]["labels"] == ["modal"]


def test_in_progress_run_can_have_queued_jobs() -> None:
    spec = JobSpec(repository="a/b", labels=["m"], runner_name="r")
    request = httpx.Request("GET", "https://api.github.com")
    with patch(
        "runner_modal.entrypoint.httpx.get",
        side_effect=[
            httpx.Response(200, json={"workflow_runs": []}, request=request),
            httpx.Response(200, json={"workflow_runs": [{"id": 7}]}, request=request),
            httpx.Response(
                200,
                json={"jobs": [{"status": "queued", "labels": ["M"]}]},
                request=request,
            ),
        ],
    ) as get:
        assert spec.has_queued_job(token="tok")
    assert get.call_args_list[0].kwargs["params"]["status"] == "queued"
    assert get.call_args_list[1].kwargs["params"]["status"] == "in_progress"
    assert (
        get.call_args.args[0] == "https://api.github.com/repos/a/b/actions/runs/7/jobs"
    )
    assert get.call_args.kwargs["params"]["filter"] == "latest"


@pytest.mark.parametrize("code", [401, 403])
@pytest.mark.parametrize("method", ["get", "post"])
def test_github_auth_failures_are_not_retried(method: str, code: int) -> None:
    spec = JobSpec(repository="a/b", labels=["m"], runner_name="r")
    with (
        patch(
            f"runner_modal.entrypoint.httpx.{method}", return_value=httpx.Response(code)
        ) as request,
        pytest.raises(AuthError, match=str(code)),
    ):
        if method == "get":
            spec.has_queued_job(token="tok")
        else:
            spec.mint_jitconfig(token="tok")
    request.assert_called_once()


def test_status_retries_transport_and_server_failures() -> None:
    spec = JobSpec(repository="a/b", labels=["m"], runner_name="r")
    request = httpx.Request("GET", "https://api.github.com/repos/a/b/actions/runs")
    with (
        patch.object(JobSpec.get_page.retry, "sleep"),
        patch(
            "runner_modal.entrypoint.httpx.get",
            side_effect=[
                httpx.Response(
                    200, json={"workflow_runs": [{"id": 7}]}, request=request
                ),
                httpx.ReadTimeout("transient"),
                httpx.Response(503, request=request),
                httpx.Response(
                    200,
                    json={"jobs": [{"status": "queued", "labels": ["m"]}]},
                    request=request,
                ),
            ],
        ) as get,
    ):
        assert spec.has_queued_job(token="tok")
    assert get.call_count == 4
    assert [call.args[0] for call in get.call_args_list[1:]] == [
        "https://api.github.com/repos/a/b/actions/runs/7/jobs"
    ] * 3
