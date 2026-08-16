from __future__ import annotations

import pytest

from src.infra.task.state_machine import InvalidTaskTransitionError, TaskStateMachine
from src.infra.task.status import TaskStatus


def test_task_lifecycle_allows_normal_run() -> None:
    machine = TaskStateMachine()
    for current, target in (
        (None, TaskStatus.QUEUED),
        (TaskStatus.QUEUED, TaskStatus.PENDING),
        (TaskStatus.PENDING, TaskStatus.STARTING),
        (TaskStatus.STARTING, TaskStatus.RUNNING),
        (TaskStatus.RUNNING, TaskStatus.COMPLETED),
    ):
        machine.validate_transition(current, target)


def test_terminal_task_cannot_resume_without_recovery_state() -> None:
    with pytest.raises(InvalidTaskTransitionError):
        TaskStateMachine().validate_transition(TaskStatus.COMPLETED, TaskStatus.RUNNING)


def test_failed_task_metadata_can_be_recovered() -> None:
    metadata = TaskStateMachine().build_metadata(
        TaskStatus.FAILED,
        run_id="run-1",
        error="sandbox disconnected",
        error_code="server_restart",
        recoverable=True,
    )
    assert metadata["current_run_id"] == "run-1"
    assert metadata["task_recoverable"] is True
