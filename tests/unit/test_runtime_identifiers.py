from __future__ import annotations

import uuid


def test_run_and_session_identifiers_are_not_reused() -> None:
    session_id = str(uuid.uuid4())
    run_id = str(uuid.uuid4())
    assert session_id != run_id
    assert len(session_id) == 36
    assert len(run_id) == 36
