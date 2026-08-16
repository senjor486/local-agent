from __future__ import annotations

from src.infra.session.dual_writer import DualEventWriter


def test_dual_writer_scopes_stream_by_session_and_run() -> None:
    writer = DualEventWriter()
    assert writer._stream_key("session-1", "run-1") == "session:session-1:run:run-1:events"
    assert writer._stream_key("session-1") == "session:session-1:events"
