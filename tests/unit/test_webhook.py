"""Tests for webhook authentication, delivery idempotency, and launcher flow."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from runner_modal.exceptions import AuthError
from runner_modal.meta import RunnerMeta
from runner_modal.runner import Runner
from runner_modal.webhook import (
    PENDING_TTL_SECONDS,
    DeliveryRecord,
    DeliveryStore,
    WebhookApp,
    WorkflowJobEvent,
)

POOL_LABELS = ["self-hosted", "modal", "acme"]
REPO = "acme/api"
HOOK = "hook"


class MemoryDict:
    """In-memory stand-in for ``modal.Dict``."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    def get(self, key: str) -> Any | None:
        return self.data.get(key)

    def put(self, key: str, value: Any, *, skip_if_exists: bool = False) -> bool:
        if skip_if_exists and key in self.data:
            return False
        self.data[key] = value
        return True

    def __setitem__(self, key: str, value: Any) -> None:
        self.data[key] = value

    def __delitem__(self, key: str) -> None:
        del self.data[key]


def payload(
    action: str = "queued", *, delivery: str = "delivery", **job: Any
) -> tuple[bytes, dict[str, str]]:
    workflow_job = {"id": 42, "run_id": 1, "labels": list(POOL_LABELS), **job}
    body = json.dumps(
        {
            "action": action,
            "workflow_job": workflow_job,
            "repository": {"full_name": REPO},
        }
    ).encode()
    headers = {
        "X-GitHub-Event": "workflow_job",
        "X-GitHub-Delivery": delivery,
        "X-Hub-Signature-256": "sha256="
        + hmac.new(HOOK.encode(), body, hashlib.sha256).hexdigest(),
        "Content-Type": "application/json",
    }
    return body, headers


def make_runner(
    *, labels: list[str] | None = None, repositories: list[str] | None = None
) -> Runner:
    runner_labels = list(POOL_LABELS) if labels is None else labels
    runner_repositories = [REPO] if repositories is None else repositories
    runner = Runner.from_name(
        "acme", labels=runner_labels, repositories=runner_repositories
    )
    runner.meta = RunnerMeta(
        name="acme",
        labels=runner_labels,
        repositories=runner_repositories,
        app_name="acme-ci",
        github_secret_name="github-token",
        webhook_secret_name="github-webhook",
    )
    return runner


def make_app() -> WebhookApp:
    with patch("runner_modal.webhook.modal.Dict.from_name", return_value=MemoryDict()):
        return WebhookApp("acme", webhook_secret=HOOK)


def test_hmac_rejects_wrong_secret_and_requires_delivery_and_signature() -> None:
    body, headers = payload()
    bad = dict(
        headers,
        **{
            "X-Hub-Signature-256": "sha256="
            + hmac.new(b"wrong", body, hashlib.sha256).hexdigest()
        },
    )
    with pytest.raises(AuthError, match="mismatch"):
        WorkflowJobEvent.from_request(body, bad, secret=HOOK)
    with pytest.raises(AuthError, match="X-GitHub-Delivery"):
        WorkflowJobEvent.from_request(
            body,
            {k: v for k, v in headers.items() if k != "X-GitHub-Delivery"},
            secret=HOOK,
        )
    with pytest.raises(AuthError, match="X-Hub-Signature-256"):
        WorkflowJobEvent.from_request(
            body,
            {k: v for k, v in headers.items() if k != "X-Hub-Signature-256"},
            secret=HOOK,
        )


def test_event_parses_form_urlencoded_github_payload() -> None:
    from urllib.parse import urlencode

    inner = json.dumps(
        {
            "action": "queued",
            "workflow_job": {"id": 7, "run_id": 1, "labels": list(POOL_LABELS)},
            "repository": {"full_name": REPO},
        }
    )
    body = urlencode({"payload": inner}).encode()
    headers = {
        "content-type": "application/x-www-form-urlencoded",
        "x-github-event": "workflow_job",
        "x-github-delivery": "d-form",
        "x-hub-signature-256": "sha256="
        + hmac.new(HOOK.encode(), body, hashlib.sha256).hexdigest(),
    }
    event = WorkflowJobEvent.from_request(body, headers, secret=HOOK)
    assert event is not None
    assert event.job_id == 7
    assert event.delivery_id == "d-form"


def test_claim_conflict_returns_existing_and_release_only_deletes_unbound_pending() -> (
    None
):
    with patch("runner_modal.webhook.modal.Dict.from_name", return_value=MemoryDict()):
        deliveries = DeliveryStore("acme")
    assert deliveries.claim("new") is None
    conflict = deliveries.claim("new")
    assert conflict is not None and conflict.status == "pending"
    deliveries.release("new")
    assert deliveries.get("new") is None

    deliveries.claim("bound")
    deliveries.bind("bound", "fc-1")
    deliveries.release("bound")
    assert deliveries.get("bound").object_id == "fc-1"  # type: ignore[union-attr]


def test_claim_overwrites_stale_unbound_pending_but_not_bound_pending() -> None:
    with patch("runner_modal.webhook.modal.Dict.from_name", return_value=MemoryDict()):
        deliveries = DeliveryStore("acme")
    deliveries.store["stale"] = DeliveryRecord(
        status="pending", ts=time.time() - PENDING_TTL_SECONDS - 1
    ).model_dump(mode="json")
    assert deliveries.claim("stale") is None
    assert deliveries.get("stale").object_id is None  # type: ignore[union-attr]
    deliveries.store["bound"] = DeliveryRecord(
        status="pending", ts=time.time() - PENDING_TTL_SECONDS - 1, object_id="call"
    ).model_dump(mode="json")
    assert deliveries.claim("bound").object_id == "call"  # type: ignore[union-attr]


def test_queued_spawns_once_and_binds_function_call_id_without_capacity_gate() -> None:
    app = make_app()
    runner = make_runner()
    call = MagicMock(object_id="fc-42")
    launcher = MagicMock()
    launcher.spawn.return_value = call
    body, headers = payload(delivery="d-queued")
    with (
        patch("runner_modal.webhook.Runner.from_name", return_value=runner),
        patch.object(runner, "hydrate"),
        patch.object(
            runner,
            "has_capacity",
            side_effect=AssertionError("capacity checked"),
            create=True,
        ),
        patch(
            "runner_modal.webhook.modal.Function.from_name", return_value=launcher
        ) as from_name,
    ):
        response = TestClient(app.fastapi).post(
            "/github", content=body, headers=headers
        )
        assert response.status_code == 202
        assert response.json() == {"object_id": "fc-42", "name": "job-42"}
        assert response.headers["X-Runner-Modal-Outcome"] == "accepted"
        from_name.assert_called_once()
        launcher.spawn.assert_called_once()
        record = app.deliveries.get("d-queued")
        assert (
            record is not None
            and record.status == "done"
            and record.object_id == "fc-42"
        )
        assert app.deliveries.store.get(f"delivery:{REPO}:{42}") == "d-queued"
        duplicate = TestClient(app.fastapi).post(
            "/github", content=body, headers=headers
        )
        assert duplicate.status_code == 202
        assert duplicate.headers["X-Runner-Modal-Outcome"] == "duplicate"
        launcher.spawn.assert_called_once()


def test_cancelled_event_cancels_queued_call_and_terminates_job() -> None:
    app = make_app()
    runner = make_runner()
    call = MagicMock(object_id="fc-42")
    launcher = MagicMock()
    launcher.spawn.return_value = call
    sandbox = MagicMock()
    with (
        patch("runner_modal.webhook.Runner.from_name", return_value=runner),
        patch.object(runner, "hydrate"),
        patch("runner_modal.webhook.modal.Function.from_name", return_value=launcher),
        patch(
            "runner_modal.webhook.modal.FunctionCall.from_id", return_value=call
        ) as from_id,
        patch(
            "runner_modal.webhook.Runner.Job.from_name", return_value=sandbox
        ) as from_job,
    ):
        client = TestClient(app.fastapi)
        body, headers = payload(delivery="d-queued")
        assert client.post("/github", content=body, headers=headers).status_code == 202
        cancel_body, cancel_headers = payload(
            "completed", delivery="d-cancelled", conclusion="cancelled"
        )
        response = client.post("/github", content=cancel_body, headers=cancel_headers)
        assert response.status_code == 204
        assert response.headers["X-Runner-Modal-Outcome"] == "cancelled"
        from_id.assert_called_once_with("fc-42", client=runner.client)
        call.cancel.assert_called_once()
        from_job.assert_called_once()
        sandbox.terminate.assert_called_once()
        assert app.deliveries.store.get(f"cancelled:{REPO}:{42}") is True


def test_in_flight_delivery_returns_503_without_spawn() -> None:
    app = make_app()
    app.deliveries.claim("d-busy")
    runner = make_runner()
    with (
        patch("runner_modal.webhook.Runner.from_name", return_value=runner),
        patch.object(runner, "hydrate"),
        patch("runner_modal.webhook.modal.Function.from_name") as from_name,
    ):
        body, headers = payload(delivery="d-busy")
        response = TestClient(app.fastapi).post(
            "/github", content=body, headers=headers
        )
        assert response.status_code == 503
        assert response.headers["X-Runner-Modal-Outcome"] == "busy"
        from_name.assert_not_called()


@pytest.mark.parametrize(
    ("labels", "repositories", "reason"),
    [
        ([*POOL_LABELS, "extra"], [REPO], "label_mismatch"),
        (POOL_LABELS, ["other/repo"], "repository_mismatch"),
    ],
)
def test_admission_mismatch_ignores_without_spawn(
    labels: list[str], repositories: list[str], reason: str
) -> None:
    runner = make_runner(labels=labels, repositories=repositories)
    with (
        patch("runner_modal.webhook.Runner.from_name", return_value=runner),
        patch.object(runner, "hydrate"),
        patch("runner_modal.webhook.modal.Function.from_name") as from_name,
    ):
        body, headers = payload()
        response = TestClient(make_app().fastapi).post(
            "/github", content=body, headers=headers
        )
        assert response.status_code == 204
        assert response.headers["X-Runner-Modal-Reason"] == reason
        from_name.assert_not_called()


def test_bad_hmac_returns_401() -> None:
    body, headers = payload()
    headers["X-Hub-Signature-256"] = (
        "sha256=" + hmac.new(b"wrong", body, hashlib.sha256).hexdigest()
    )
    response = TestClient(make_app().fastapi).post(
        "/github", content=body, headers=headers
    )
    assert response.status_code == 401
    assert response.headers["X-Runner-Modal-Outcome"] == "auth"


def test_ambiguous_spawn_failure_retains_claim_and_returns_server_error() -> None:
    app = make_app()
    runner = make_runner()
    body, headers = payload(delivery="d-spawn-fail")
    launcher = MagicMock()
    launcher.spawn.side_effect = RuntimeError("spawn failed")
    with (
        patch("runner_modal.webhook.Runner.from_name", return_value=runner),
        patch.object(runner, "hydrate"),
        patch("runner_modal.webhook.modal.Function.from_name", return_value=launcher),
    ):
        response = TestClient(app.fastapi, raise_server_exceptions=False).post(
            "/github", content=body, headers=headers
        )
        launcher.spawn.assert_called_once()
    assert response.status_code == 500
    record = app.deliveries.get("d-spawn-fail")
    assert record is not None and record.status == "spawning"


def test_bind_failure_returns_503_without_releasing_claim() -> None:
    app = make_app()
    runner = make_runner()
    body, headers = payload(delivery="d-bind-fail")
    with (
        patch("runner_modal.webhook.Runner.from_name", return_value=runner),
        patch.object(runner, "hydrate"),
        patch(
            "runner_modal.webhook.modal.Function.from_name",
            return_value=MagicMock(
                spawn=MagicMock(return_value=MagicMock(object_id="fc"))
            ),
        ),
        patch.object(app.deliveries, "bind", side_effect=RuntimeError("dict down")),
    ):
        response = TestClient(app.fastapi).post(
            "/github", content=body, headers=headers
        )
    assert response.status_code == 503
    assert response.headers["X-Runner-Modal-Outcome"] == "bind_failed"
    record = app.deliveries.get("d-bind-fail")
    assert record is not None and record.status == "spawning"
    with patch("runner_modal.webhook.time.time", return_value=record.ts + 3600):
        assert app.deliveries.claim("d-bind-fail") == record


def test_mark_done_failure_still_accepts_bound_call() -> None:
    app = make_app()
    runner = make_runner()
    body, headers = payload(delivery="d-mark-fail")
    launcher = MagicMock()
    launcher.spawn.return_value = MagicMock(object_id="fc")
    with (
        patch("runner_modal.webhook.Runner.from_name", return_value=runner),
        patch.object(runner, "hydrate"),
        patch("runner_modal.webhook.modal.Function.from_name", return_value=launcher),
        patch.object(
            app.deliveries, "mark_done", side_effect=RuntimeError("dict down")
        ),
    ):
        response = TestClient(app.fastapi).post(
            "/github", content=body, headers=headers
        )
    assert response.status_code == 202
    assert response.json()["object_id"] == "fc"
    assert app.deliveries.get("d-mark-fail").object_id == "fc"  # type: ignore[union-attr]


def test_ignored_event_returns_204_with_reason() -> None:
    body, headers = payload("completed")
    response = TestClient(make_app().fastapi).post(
        "/github", content=body, headers=headers
    )
    assert response.status_code == 204
    assert response.headers["X-Runner-Modal-Outcome"] == "ignored"
    assert response.headers["X-Runner-Modal-Reason"] == "event_filtered"


@pytest.mark.parametrize(
    ("labels", "reason"),
    [(["modal", "acme"], "missing_self_hosted"), ([], "empty_pool_labels")],
)
def test_missing_self_hosted_or_empty_pool_is_ignored(
    labels: list[str], reason: str
) -> None:
    runner = make_runner(labels=labels)
    with (
        patch("runner_modal.webhook.Runner.from_name", return_value=runner),
        patch.object(runner, "hydrate"),
        patch("runner_modal.webhook.modal.Function.from_name") as from_name,
    ):
        body, headers = payload(
            labels=[] if reason == "missing_self_hosted" else list(POOL_LABELS)
        )
        response = TestClient(make_app().fastapi).post(
            "/github", content=body, headers=headers
        )
    assert response.status_code == 204
    assert response.headers["X-Runner-Modal-Reason"] == reason
    from_name.assert_not_called()


def test_cancelled_event_skips_repository_mismatch() -> None:
    runner = make_runner(repositories=["other/repo"])
    with (
        patch("runner_modal.webhook.Runner.from_name", return_value=runner),
        patch.object(runner, "hydrate"),
        patch("runner_modal.webhook.modal.FunctionCall.from_id") as from_id,
        patch("runner_modal.webhook.Runner.Job.from_name") as from_job,
    ):
        body, headers = payload("completed", conclusion="cancelled")
        response = TestClient(make_app().fastapi).post(
            "/github", content=body, headers=headers
        )
    assert response.status_code == 204
    assert response.headers["X-Runner-Modal-Outcome"] == "ignored"
    assert response.headers["X-Runner-Modal-Reason"] == "repository_mismatch"
    from_id.assert_not_called()
    from_job.assert_not_called()


def test_health_reports_labels_and_concurrency() -> None:
    runner = make_runner()
    runner.meta = RunnerMeta(
        name="acme",
        labels=list(POOL_LABELS),
        repositories=[REPO],
        max_concurrent=20,
        app_name="acme-ci",
        webhook_function="webhook",
        github_secret_name="github-token",
        webhook_secret_name="github-webhook",
        job_image_name="acme-job",
    )
    from types import SimpleNamespace

    info = SimpleNamespace(
        name="acme",
        labels=POOL_LABELS,
        repositories=[REPO],
        active_runners=2,
        max_concurrent=20,
    )
    with (
        patch("runner_modal.webhook.Runner.from_name", return_value=runner),
        patch.object(runner, "info", return_value=info),
    ):
        response = TestClient(make_app().fastapi).get("/health")
    assert response.status_code == 200
    assert response.json() == {
        "runner": "acme",
        "labels": POOL_LABELS,
        "repositories": 1,
        "active_runners": 2,
        "max_concurrent": 20,
    }
