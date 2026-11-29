"""Webhook FastAPI face, delivery store, Modal ASGI entry (not exported)."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import logging
import os
import time
from collections.abc import Mapping
from typing import Literal, Self

import modal
from fastapi import FastAPI, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from runner_modal.entrypoint import JobSpec
from runner_modal.exceptions import AuthError
from runner_modal.meta import LAUNCH_FUNCTION
from runner_modal.runner import Runner

PENDING_TTL_SECONDS = 15 * 60
OUTCOME_HEADER = "X-Runner-Modal-Outcome"
REASON_HEADER = "X-Runner-Modal-Reason"

log = logging.getLogger("runner_modal.webhook")


def webhook() -> FastAPI:
    """Modal ASGI entry — mounted env only (KeyError if missing)."""
    return WebhookApp(
        os.environ["RUNNER_MODAL_NAME"],
        webhook_secret=os.environ["WEBHOOK_SECRET"],
    ).fastapi


class DeliveryRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: Literal["pending", "spawning", "done"]
    ts: float
    object_id: str | None = None


class Repository(BaseModel):
    model_config = ConfigDict(frozen=True)

    full_name: str


class WorkflowJob(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: int
    run_id: int = 0
    conclusion: str | None = None
    labels: list[str] = Field(default_factory=list)


class WorkflowJobEvent(BaseModel):
    """GitHub ``workflow_job`` event; construct via ``from_request`` (HMAC first)."""

    model_config = ConfigDict(frozen=True)

    action: str
    workflow_job: WorkflowJob
    repository: Repository
    delivery_id: str = ""

    @property
    def job_id(self) -> int:
        return self.workflow_job.id

    @property
    def labels(self) -> list[str]:
        return list(self.workflow_job.labels)

    @property
    def repo(self) -> str:
        return self.repository.full_name

    @classmethod
    def from_request(
        cls,
        body: bytes,
        headers: Mapping[str, str],
        *,
        secret: str,
    ) -> Self | None:
        if not secret:
            raise AuthError("webhook secret is required")

        hdrs = {k.lower(): v for k, v in headers.items()}
        signature = hdrs.get("x-hub-signature-256")
        if not signature or not signature.startswith("sha256="):
            raise AuthError("missing or invalid X-Hub-Signature-256")
        expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        received = signature.removeprefix("sha256=")
        try:
            matched = hmac.compare_digest(expected, received)
        except ValueError as e:
            raise AuthError("webhook signature mismatch") from e
        if not matched:
            raise AuthError("webhook signature mismatch")

        delivery = hdrs.get("x-github-delivery")
        if not delivery:
            raise AuthError("missing X-GitHub-Delivery")

        event_name = hdrs.get("x-github-event", "")
        if event_name and event_name != "workflow_job":
            return None

        payload = body
        content_type = hdrs.get("content-type", "")
        if "application/x-www-form-urlencoded" in content_type or payload.startswith(
            b"payload="
        ):
            from urllib.parse import parse_qs

            form = parse_qs(payload.decode(), keep_blank_values=True)
            values = form.get("payload") or []
            if not values:
                raise AuthError("missing form payload field")
            payload = values[0].encode()

        event = cls.model_validate_json(payload)
        if event.action == "completed" and event.workflow_job.conclusion == "cancelled":
            event = event.model_copy(update={"action": "cancelled"})
        if event.action not in ("queued", "cancelled"):
            return None

        return event.model_copy(update={"delivery_id": delivery})


class HealthResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    # HTTP 200 is success; no ``ok: bool`` field.
    runner: str
    labels: list[str]
    repositories: int
    active_runners: int
    max_concurrent: int | None


class JobAccepted(BaseModel):
    model_config = ConfigDict(frozen=True)

    object_id: str
    name: str | None = None


class DeliveryStore:
    """Delivery-ID idempotency (Modal Dict).

    Claim before spawn; spawning or bound rows are never TTL-reclaimed.
    """

    def __init__(self, runner_name: str) -> None:
        self.store = modal.Dict.from_name(
            f"{runner_name}-runner-deliveries",
            create_if_missing=True,
        )

    def get(self, delivery_id: str) -> DeliveryRecord | None:
        val = self.store.get(delivery_id)
        if val is None:
            return None
        try:
            return DeliveryRecord.model_validate(val)
        except ValidationError:
            return None

    def claim(self, delivery_id: str) -> DeliveryRecord | None:
        """Claim ``delivery_id``. Returns ``None`` if this caller won.

        Existing keys return the stored record. Stale pending without
        ``object_id`` is overwritten in place. Spawning or bound rows are
        never reclaimed.
        """
        existing = self.get(delivery_id)
        if existing is not None:
            if existing.object_id is not None:
                return existing
            if (
                existing.status == "pending"
                and time.time() - existing.ts > PENDING_TTL_SECONDS
            ):
                pending = DeliveryRecord(status="pending", ts=time.time())
                self.store[delivery_id] = pending.model_dump(mode="json")
                return None
            return existing

        pending = DeliveryRecord(status="pending", ts=time.time())
        written = self.store.put(
            delivery_id,
            pending.model_dump(mode="json"),
            skip_if_exists=True,
        )
        if written:
            return None
        return self.get(delivery_id)

    def start_spawn(self, delivery_id: str) -> None:
        # Once spawn can have side effects, an unbound claim must not age out.
        self.store[delivery_id] = DeliveryRecord(
            status="spawning", ts=time.time()
        ).model_dump(mode="json")

    def bind(self, delivery_id: str, object_id: str) -> None:
        self.store[delivery_id] = DeliveryRecord(
            status="pending",
            ts=time.time(),
            object_id=object_id,
        ).model_dump(mode="json")

    def mark_done(self, delivery_id: str, object_id: str) -> None:
        record = DeliveryRecord(status="done", ts=time.time(), object_id=object_id)
        self.store[delivery_id] = record.model_dump(mode="json")

    def link_job(self, repository: str, job_id: int, delivery_id: str) -> None:
        self.store[f"delivery:{repository.casefold()}:{job_id}"] = delivery_id

    def cancel_job(self, repository: str, job_id: int) -> str | None:
        self.store[f"cancelled:{repository.casefold()}:{job_id}"] = True
        delivery_id = self.store.get(f"delivery:{repository.casefold()}:{job_id}")
        record = self.get(delivery_id) if delivery_id else None
        return record.object_id if record else None

    def is_cancelled(self, repository: str, job_id: int) -> bool:
        return bool(self.store.get(f"cancelled:{repository.casefold()}:{job_id}"))

    def release(self, delivery_id: str) -> None:
        """Delete claim only while pending and still unbound."""
        record = self.get(delivery_id)
        if (
            record is not None
            and record.status == "pending"
            and record.object_id is None
        ):
            del self.store[delivery_id]


class WebhookApp:
    """ASGI control plane for one named Runner."""

    def __init__(self, runner_name: str, *, webhook_secret: str) -> None:
        if not webhook_secret:
            raise AuthError("webhook_secret is required")
        self.runner_name = runner_name
        self.webhook_secret = webhook_secret
        self.deliveries = DeliveryStore(runner_name)
        self.fastapi = FastAPI()
        self.fastapi.get("/health", response_model=HealthResponse)(self.health)
        self.fastapi.post(
            "/github",
            response_model=JobAccepted,
            responses={
                204: {"description": "Event ignored"},
                503: {"description": "Capacity full or delivery in progress"},
            },
        )(self.github_webhook)

    def outcome(self, outcome: str, reason: str | None = None) -> dict[str, str]:
        headers = {OUTCOME_HEADER: outcome}
        if reason:
            headers[REASON_HEADER] = reason
        return headers

    def ignore(self, reason: str) -> Response:
        return Response(
            status_code=status.HTTP_204_NO_CONTENT,
            headers=self.outcome("ignored", reason),
        )

    def accept(self, body: JobAccepted, *, outcome: str = "accepted") -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_202_ACCEPTED,
            content=body.model_dump(mode="json"),
            headers=self.outcome(outcome),
        )

    def health(self) -> HealthResponse:
        info = Runner.from_name(self.runner_name).info()
        return HealthResponse(
            runner=info.name,
            labels=list(info.labels),
            repositories=len(info.repositories),
            active_runners=info.active_runners,
            max_concurrent=info.max_concurrent,
        )

    async def github_webhook(self, request: Request) -> JobAccepted | Response:
        body = await request.body()
        headers = {k: v for k, v in request.headers.items()}
        return await asyncio.to_thread(self.process_webhook, body, headers)

    def process_webhook(
        self, body: bytes, headers: dict[str, str]
    ) -> JobAccepted | Response:
        try:
            event = WorkflowJobEvent.from_request(
                body, headers, secret=self.webhook_secret
            )
        except AuthError as e:
            log.info(
                "webhook auth_failed runner=%s detail=%s",
                self.runner_name,
                e,
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=str(e),
                headers=self.outcome("auth", "hmac"),
            ) from e
        except ValidationError as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)
            ) from e

        if event is None:
            log.info(
                "webhook ignored runner=%s reason=event_filtered",
                self.runner_name,
            )
            return self.ignore("event_filtered")

        runner = Runner.from_name(self.runner_name)
        reason = runner.admit_reason(event.labels, event.repo)
        if reason is not None:
            log.info(
                "webhook ignored runner=%s delivery=%s repo=%s action=%s reason=%s",
                self.runner_name,
                event.delivery_id,
                event.repo,
                event.action,
                reason,
            )
            return self.ignore(reason)

        if event.action == "cancelled":
            runner.hydrate()
            app_name = runner.meta.app_name
            call_id = self.deliveries.cancel_job(event.repo, event.job_id)
            try:
                if call_id:
                    with contextlib.suppress(modal.exception.NotFoundError):
                        modal.FunctionCall.from_id(
                            call_id, client=runner.client
                        ).cancel()
            finally:
                if app_name:
                    with contextlib.suppress(
                        LookupError, modal.exception.NotFoundError
                    ):
                        Runner.Job.from_name(
                            app_name,
                            f"job-{event.job_id}",
                            environment_name=runner.environment_name,
                            client=runner.client,
                        ).terminate()
            log.info(
                "webhook cancelled runner=%s delivery=%s job_id=%s",
                self.runner_name,
                event.delivery_id,
                event.job_id,
            )
            return Response(
                status_code=status.HTTP_204_NO_CONTENT,
                headers=self.outcome("cancelled"),
            )

        existing = self.deliveries.claim(event.delivery_id)
        if existing is not None:
            if existing.object_id:
                log.info(
                    "webhook duplicate runner=%s delivery=%s object_id=%s",
                    self.runner_name,
                    event.delivery_id,
                    existing.object_id,
                )
                return self.accept(
                    JobAccepted(object_id=existing.object_id), outcome="duplicate"
                )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="delivery in progress",
                headers=self.outcome("busy", "delivery_in_progress"),
            )

        job_name = f"job-{event.job_id}"
        try:
            runner.hydrate()
            if self.deliveries.is_cancelled(event.repo, event.job_id):
                self.deliveries.release(event.delivery_id)
                return self.ignore("cancelled")
            if not runner.meta.app_name:
                raise LookupError(f"Runner {runner.name!r} is not deployed")
            spec = JobSpec(
                repository=event.repo,
                labels=list(dict.fromkeys([*event.labels, *runner.meta.labels])),
                runner_name=job_name,
                runner_group_id=runner.meta.runner_group_id,
                github_enterprise_domain=runner.meta.github_enterprise_domain,
            )
            launcher = modal.Function.from_name(
                runner.meta.app_name,
                LAUNCH_FUNCTION,
                environment_name=runner.environment_name,
                client=runner.client,
            )
            self.deliveries.link_job(event.repo, event.job_id, event.delivery_id)
            launcher.hydrate()
            self.deliveries.start_spawn(event.delivery_id)
        except Exception:
            self.deliveries.release(event.delivery_id)
            raise

        # An RPC failure can leave submission ambiguous; keep the claim fenced.
        call = launcher.spawn(spec, event.job_id)
        try:
            self.deliveries.bind(event.delivery_id, call.object_id)
            if self.deliveries.is_cancelled(event.repo, event.job_id):
                call.cancel()
        except Exception:
            log.exception(
                "webhook bind_failed runner=%s delivery=%s",
                self.runner_name,
                event.delivery_id,
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="delivery bind failed",
                headers=self.outcome("bind_failed"),
            ) from None
        with contextlib.suppress(Exception):
            self.deliveries.mark_done(event.delivery_id, call.object_id)
        return self.accept(JobAccepted(object_id=call.object_id, name=job_name))
