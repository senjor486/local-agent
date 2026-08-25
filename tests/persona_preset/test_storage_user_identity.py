from __future__ import annotations

from bson import ObjectId

from src.infra.persona_preset.storage import PersonaPresetStorage


def test_persona_preferences_match_localagent_string_user_ids() -> None:
    query = PersonaPresetStorage._user_query("user-uuid-1")

    assert {"id": "user-uuid-1"} in query["$or"]
    assert {"_id": "user-uuid-1"} in query["$or"]


def test_persona_preferences_also_match_legacy_object_ids() -> None:
    user_id = str(ObjectId())
    query = PersonaPresetStorage._user_query(user_id)

    assert {"_id": ObjectId(user_id)} in query["$or"]
