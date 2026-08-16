from __future__ import annotations

from src.writer.presenter import EventPresenter


def test_presenter_checkpoint_event_keeps_action_and_state() -> None:
    presenter = EventPresenter("session-1", "run-1", "fast")
    event = presenter.checkpoint("tool:completed", {"status": "running"})
    assert event["event"] == "checkpoint"
    assert event["data"]["action"] == "tool:completed"
    assert event["data"]["state"]["status"] == "running"
