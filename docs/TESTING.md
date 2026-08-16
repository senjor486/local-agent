# LocalAgent 测试说明

## 测试分层

- `tests/test_runtime_imports.py`：应用和 Agent Runtime 的导入冒烟测试。
- `tests/test_admin_mcp_api.py`：管理员 MCP 权限、系统 MCP 角色可见性。
- `tests/test_task_state_machine.py`：任务状态流转和可恢复失败的元数据。
- `tests/test_artifact_delivery.py`：项目交付文件路径和 ZIP 文件名安全性。

这些测试使用 fake 输入或临时目录，不会调用真实 LLM、MCP 服务或 Daytona。真实集成应另建带独立 API Key 的 smoke test，避免日常回归测试产生费用和不稳定性。

## Docker 执行

先构建运行镜像，再执行测试 profile：

```powershell
docker compose up -d --build localagent
docker compose --profile test run --rm localagent-test
```

单独执行一个测试文件：

```powershell
docker compose --profile test run --rm localagent-test /app/.venv/bin/python -m pytest -q tests/test_admin_mcp_api.py
```
