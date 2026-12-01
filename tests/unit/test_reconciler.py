from unittest.mock import MagicMock, patch

import pytest

from runner_modal.entrypoint import JobSpec, WorkflowJob
from runner_modal.reconciler import OBSERVED_KEY, aged_jobs, reconcile, shortfall
from runner_modal.runner import Runner


@pytest.mark.parametrize(
    ("aged", "backlog", "running", "sandboxes", "busy", "expected"),
    [
        (13, 0, 2, 2, 2, 0),  # busy at the cap
        (1, 0, 1, 0, 0, 0),  # not yet registered
        (0, 0, 0, 0, 0, 0),  # no aged jobs
        (3, 1, 0, 0, 0, 1),  # dropped launches, one free slot
        (1, 0, 0, 1, 0, 0),  # idle Sandbox surviving a launcher
    ],
)
def test_shortfall(aged, backlog, running, sandboxes, busy, expected):
    assert shortfall(aged, backlog, running, sandboxes, busy, limit=2) == expected


def test_only_continuously_observed_jobs_age_into_recovery():
    observed, aged = aged_jobs([1, 2], {1: 100.0, 3: 20.0}, 189.0)
    assert aged == []
    assert observed == {1: 100.0, 2: 189.0}
    _, aged = aged_jobs([1, 2, 3], observed, 190.0)
    assert aged == [1]


def test_pass_submits_only_aged_unassigned_jobs_not_already_covered(monkeypatch):
    monkeypatch.setenv("RUNNER_MODAL_NAME", "pool")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    runner = MagicMock()
    runner.meta.app_name = "app"
    runner.meta.labels = ["pool"]
    runner.meta.repositories = ["org/repo"]
    runner.meta.max_concurrent = 2
    runner.meta.github_enterprise_domain = None
    runner.meta.runner_group_id = 1
    runner.meta_dict = {OBSERVED_KEY: {1: 1.0, 2: 1.0, 3: 1.0}}
    runner.admit_reason.return_value = None
    jobs = [
        WorkflowJob(id=1, labels=["pool"], status="queued"),
        WorkflowJob(id=2, labels=["pool"], status="queued"),
        WorkflowJob(id=3, labels=["pool"], status="queued", runner_id=4),
        WorkflowJob(id=4, labels=["pool"], status="queued"),
    ]
    sandbox = MagicMock()
    sandbox.get_tags.return_value = {"github-runner": "job-1"}
    with (
        patch.object(Runner, "from_name", return_value=runner),
        patch.object(JobSpec, "workflow_jobs", return_value=iter(jobs)),
        patch("runner_modal.reconciler.time.time", return_value=100.0),
        patch("runner_modal.reconciler.modal.Sandbox.list", return_value=[sandbox]),
        patch("runner_modal.reconciler.modal.Function.from_name") as launcher,
    ):
        function = launcher.return_value
        stats = function.get_current_stats.return_value
        stats.backlog = 0
        stats.num_running_inputs = 1
        reconcile()
    function.spawn.assert_called_once()
    assert function.spawn.call_args.args[0].queued_job_id == 2
