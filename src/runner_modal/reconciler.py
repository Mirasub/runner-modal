"""Recover dropped webhook launches from bounded GitHub demand snapshots."""

import logging
import os
import time
from collections.abc import Sequence

import modal

from runner_modal.entrypoint import JobSpec
from runner_modal.meta import (
    JOB_KIND,
    KIND_TAG,
    LAUNCH_FUNCTION,
    POOL_TAG,
    RUNNER_NAME_TAG,
)
from runner_modal.runner import Runner

MIN_QUEUE_SECONDS = 90
INTERVAL_MINUTES = 3
OBSERVED_KEY = "reconcile-queued"
log = logging.getLogger(__name__)


def shortfall(
    aged: int,
    backlog: int,
    running: int,
    sandboxes: int,
    busy: int,
    *,
    limit: int | None,
) -> int:
    # Running inputs normally own the Sandboxes, so don't add these signals.
    outstanding = backlog + max(running, sandboxes)
    covered = max(0, outstanding - busy)
    missing = aged - covered
    return max(0, missing if limit is None else min(missing, limit - outstanding))


def aged_jobs(
    queued: Sequence[int], previous: dict[int, float], now: float
) -> tuple[dict[int, float], list[int]]:
    observed = {job_id: previous.get(job_id, now) for job_id in queued}
    return observed, [
        job_id for job_id, first in observed.items() if now - first >= MIN_QUEUE_SECONDS
    ]


def reconcile() -> None:
    runner = Runner.from_name(os.environ["RUNNER_MODAL_NAME"])
    token = os.environ["GITHUB_TOKEN"]
    runner.hydrate()
    if runner.meta_dict is None or runner.meta.app_name is None:
        raise LookupError(f"Runner {runner.name!r} is not deployed")

    queued: dict[int, JobSpec] = {}
    assigned: set[str] = set()
    for repo in runner.meta.repositories:
        pool = JobSpec(
            repository=repo,
            labels=runner.meta.labels,
            runner_name="",
            runner_group_id=runner.meta.runner_group_id,
            github_enterprise_domain=runner.meta.github_enterprise_domain,
        )
        for job in pool.workflow_jobs(token=token):
            if job.status in ("queued", "in_progress") and job.runner_name:
                assigned.add(job.runner_name)
            if (
                job.id is not None
                and job.status == "queued"
                and not job.runner_id
                and not job.runner_name
                and runner.admit_reason(job.labels, repo) is None
            ):
                queued[job.id] = JobSpec(
                    repository=repo,
                    labels=list(dict.fromkeys([*job.labels, *pool.labels])),
                    runner_name=f"job-{job.id}",
                    runner_group_id=pool.runner_group_id,
                    github_enterprise_domain=pool.github_enterprise_domain,
                    queued_job_id=job.id,
                )

    observed, aged = aged_jobs(
        list(queued), runner.meta_dict.get(OBSERVED_KEY, {}), time.time()
    )
    runner.meta_dict[OBSERVED_KEY] = observed
    launcher = modal.Function.from_name(
        runner.meta.app_name,
        LAUNCH_FUNCTION,
        environment_name=runner.environment_name,
        client=runner.client,
    )
    sandboxes = list(
        modal.Sandbox.list(
            app_id=runner.job_app().app_id,
            tags={KIND_TAG: JOB_KIND, POOL_TAG: runner.name},
            client=runner.client,
        )
    )
    names = {sandbox.get_tags().get(RUNNER_NAME_TAG) for sandbox in sandboxes}
    stats = launcher.get_current_stats()
    busy = len(assigned.intersection(names))
    budget = shortfall(
        len(aged),
        stats.backlog,
        stats.num_running_inputs,
        len(sandboxes),
        busy,
        limit=runner.meta.max_concurrent,
    )
    launched = 0
    try:
        for job_id in aged:
            if launched >= budget:
                break
            spec = queued[job_id]
            if spec.runner_name in names:
                continue
            launcher.spawn(spec)
            launched += 1
    finally:
        log.info(
            "reconcile runner=%s queued=%d aged=%d covered=%d launched=%d",
            runner.name,
            len(queued),
            len(aged),
            max(
                0, stats.backlog + max(stats.num_running_inputs, len(sandboxes)) - busy
            ),
            launched,
        )
