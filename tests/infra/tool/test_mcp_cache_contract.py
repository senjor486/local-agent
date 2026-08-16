from __future__ import annotations

from src.infra.tool.mcp_cache import compute_config_hash


def test_mcp_config_hash_is_order_independent() -> None:
    left = {"mcpServers": {"search": {"command": "uvx", "args": ["tool"]}}}
    right = {"mcpServers": {"search": {"args": ["tool"], "command": "uvx"}}}
    assert compute_config_hash(left) == compute_config_hash(right)


def test_mcp_config_hash_changes_when_server_changes() -> None:
    base = {"mcpServers": {"search": {"command": "uvx"}}}
    changed = {"mcpServers": {"search": {"command": "npx"}}}
    assert compute_config_hash(base) != compute_config_hash(changed)
