# LocalAgent 测试方案

LocalAgent 不是普通 CRUD 项目，它同时包含后端 API、SSE 流式、Agent runtime、LLM 调用、MCP、Skill、Sandbox、前端状态展示。因此测试要分层做，不能只依赖单元测试。

## 1. 测试分层

### 1. 静态检查

目标：先确认代码能 import、能编译，避免低级语法错误。

```powershell
python -m py_compile src\infra\local_task.py
python -m py_compile src\api\routes\settings.py
python -m py_compile src\infra\user_settings.py
node --check frontend\app.js
```

适合每次改后端路由、Agent runtime、前端 JS 后立刻跑。

### 2. 容器健康检查

目标：确认 Docker 依赖和服务入口可用。

```powershell
docker compose up -d --build localagent
curl http://127.0.0.1:8001/api/health
```

期望返回：

```json
{"status":"ok"}
```

### 3. API 冒烟测试

目标：确认最核心链路可跑通：登录、鉴权、创建 run、SSE 事件、runtime 状态。

项目已新增脚本：

```powershell
python scripts\smoke_test.py --base-url http://127.0.0.1:8001
```

默认账号：

```text
demo / demo12345
```

这个脚本会检查：

- `/api/health`
- `/api/auth/login`
- `/api/auth/me`
- `POST /api/chat/stream`
- `GET /api/chat/sessions/{session_id}/stream`
- `GET /api/chat/sessions/{session_id}/status`
- `GET /api/chat/runs/{run_id}/runtime`

如果 `sse/terminal` 失败，说明 run 没有正常结束，优先看容器日志。

### 4. Agent 功能验收

目标：确认不同 Agent 的用户体验和工程化行为符合预期。

Fast Agent：

```text
用一句中文回复：fast ok
```

期望：

- 有流式输出。
- 不应该创建 sandbox。
- runtime 里能看到 MCP/Skill 状态。

Search Agent：

```text
创建一个最小 HTML 页面，标题是 LocalAgent Test，并 reveal_project 给我预览。
```

期望：

- 出现计划表/todo。
- 出现 sandbox:ready。
- 出现工具调用。
- 最终出现可点击预览/交付链接。

Team Agent：

```text
批量生成 4 张电商图的执行方案，并拆成策划、视觉、执行、质检角色协作。
```

期望：

- 出现总计划表。
- 出现 create team 或团队分工事件。
- 不是一步直接给最终结果。

### 5. MCP 验收

目标：确认 MCP 不只是“保存了配置”，而是运行时真的可用。

检查设置页：

- MCP 服务存在。
- 对应服务已勾选启用。
- API key 不应该被错误保存成 `env_keys` 的值，应该保存为 env 变量。

检查运行时右侧面板：

- streamable HTTP/SSE MCP：期望 `MCP: loaded`、`tools > 0`、`servers: xxx`。
- stdio/sandbox MCP：期望 `sandbox MCP: xxx`，Agent 通过 `execute + mcporter` 调用。
- 如果显示 `servers: none` 且 `sandbox MCP: none`，说明没有真正加载。

测试提示词：

```text
请列出当前可用的 MCP 工具，并选择合适工具完成一次简单查询。
```

### 6. Skill 验收

目标：确认 Skill 导入后能进入 Agent 上下文，并可按需读取。

手动步骤：

1. 设置页导入一个包含 `SKILL.md` 的 Skill。
2. 在 Skill 文件树里新增 `references/example.md`。
3. 保存。
4. 发起任务，让 Agent 使用该 Skill。

期望：

- Skill 列表显示文件数。
- runtime 的 Skills 面板显示 loaded。
- Agent 知道 `/skills/{name}/SKILL.md` 是入口。
- 如需执行脚本，Agent 会先 transfer 到 sandbox，而不是直接 shell 访问 `/skills/`。

### 7. 历史会话和恢复测试

目标：确认历史会话不会卡死，恢复不是简单新任务。

测试步骤：

1. 发起一个 search agent 任务。
2. 中途取消或制造失败。
3. 点击恢复。

期望：

- 新 run 有 `resumed_from_run_id`。
- session_id 复用。
- checkpoint/thread_id 复用。
- 前端不会因为历史 trace 太大卡死。

## 2. 推荐日常测试顺序

每次改代码后，按这个顺序：

```powershell
python -m py_compile src\infra\local_task.py
python -m py_compile src\api\routes\settings.py
node --check frontend\app.js
docker compose up -d --build localagent
python scripts\smoke_test.py --base-url http://127.0.0.1:8001
```

如果只改前端静态文件，通常不需要 rebuild，因为 `frontend` 已经挂载到容器：

```powershell
node --check frontend\app.js
```

然后刷新浏览器即可。

如果改了 `src/` 后端代码，必须 rebuild，因为当前 `docker-compose.yml` 没有挂载 `src`：

```powershell
docker compose up -d --build localagent
```

## 3. 怎么定位失败

- 健康检查失败：服务没启动、端口不对、Docker 依赖没起来。
- 登录失败：默认账号没创建、MongoDB 数据旧、密码被改。
- `chat/start` 失败：鉴权、请求 schema、TaskManager 初始化问题。
- SSE 没 chunk：LLM 调用失败、流式解析失败、run 卡住。
- SSE 有 error：看 error 的 `type` 和 `trace_id`，再查容器日志。
- MCP tools 为 0：MCP 配置没有启用、握手失败、stdio 没进 sandbox。
- Sandbox 无 ready：Daytona/E2B key、网络、远程 sandbox 创建失败。
- reveal 链接打不开：artifact/reveal_file/reveal_project 链路问题，不一定是文件没生成。

## 4. 后续应该补的自动化测试

- `tests/test_auth_api.py`：注册、登录、me。
- `tests/test_settings_api.py`：模型、MCP、Skill 的增删改查。
- `tests/test_skill_storage.py`：多文件 Skill 导入、保存、删除、缓存失效。
- `tests/test_mcp_config.py`：stdio 与 streamable HTTP 配置归一化。
- `tests/test_local_task_streaming.py`：模拟 OpenAI SSE 响应，覆盖 `_consume_stream_response`。
- `tests/test_recovery.py`：恢复任务保留 `resumed_from_run_id` 和 session metadata。

