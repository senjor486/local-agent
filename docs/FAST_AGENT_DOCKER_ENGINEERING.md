# FastAgent Docker Engineering Notes

这份文档用于解释当前 `LocalAgent` 中 Docker 模式下的 FastAgent 工程化实现，重点面向求职面试表达。

## 运行方式

Docker 模式通过 `docker-compose.yml` 拉起三类服务：

- `localagent-app`: FastAPI + Agent runtime
- `localagent-redis`: Redis，用于缓存、pub/sub、任务/模型配置相关能力
- `localagent-mongodb`: MongoDB，用于 checkpoint、store、trace/配置类持久化能力

启动命令：

```powershell
docker compose up --build
```

访问：

```text
http://127.0.0.1:8000
```

默认账号：

```text
demo / demo12345
```

## FastAgent 做了什么

FastAgent 是一个“快速响应、无沙箱”的 Agent。它参考 LambChat 的 Fast Agent，核心目标是：

- 不启动远程 sandbox，降低延迟。
- 使用 DeepAgents 作为内层执行器。
- 使用 LangGraph 包装外层 agent 节点。
- 支持工具、Skills、子 Agent、checkpoint、事件流和取消。
- 适合直接问答、轻量工具调用、工程解释、快速任务执行。

## 请求链路

一次 FastAgent 请求的链路是：

```text
前端提交消息
  -> POST /api/chat/stream
  -> 创建 session / run / user message
  -> LocalTaskManager 创建 asyncio background task
  -> Docker 模式 LOCAL_FAST_AGENT_RUNTIME=deepagents
  -> 加载 src.agents.fast_agent.FastAgent
  -> FastAgent 初始化 LangGraph 外层图
  -> FastAgentContext 加载工具和 Skills
  -> fast_agent_node 创建 DeepAgents 内层图
  -> LLMClient 创建 OpenAI-compatible LangChain ChatModel
  -> DeepAgents 执行推理/工具/子 Agent
  -> AgentEventProcessor 把 LangChain events 转成前端 SSE events
  -> QueuePresenter 推送 SSE 并持久化 run_events
  -> assistant message 写入 MongoDB
  -> status/events API 支持后续观测和回放
```

## 工程模块

### 1. Docker Runtime

文件：

- `Dockerfile`
- `docker-compose.yml`

实现点：

- App 容器用 Python 3.12。
- 使用 `uv sync` 安装完整 `pyproject.toml` 依赖。
- Redis/Mongo 通过 compose 服务名注入：
  - `REDIS_URL=redis://redis:6379/0`
  - `MONGODB_URL=mongodb://mongodb:27017`
- Docker 模式打开：
  - `LOCAL_FAST_AGENT_RUNTIME=deepagents`
  - `CHECKPOINT_BACKEND=mongodb`

面试说法：

> 我把运行环境容器化，避免本地虚拟环境依赖污染。Redis/Mongo 作为基础设施由 Docker Compose 拉起，应用只通过环境变量感知依赖。

### 2. TaskManager

文件：

- `src/infra/local_task.py`

实现点：

- `submit()` 创建后台 `asyncio.Task`。
- 每个 run 有独立 `run_id`。
- 支持 status：`pending/running/completed/failed/cancelled/cancelling`。
- 支持 cancel：通过 `task.cancel()` 中断运行。
- 支持 resume skeleton：找到最近失败/取消的 run，重放最后一条 user message。
- Docker 模式下 `fast` 走真实 DeepAgents FastAgent。
- 本地缺依赖时保留 fallback agent。

面试说法：

> TaskManager 负责运行生命周期，而不是业务推理。它把请求变成 run，把 run 变成可观测、可取消、可恢复的后台任务。

### 3. FastAgent 外层 LangGraph

文件：

- `src/agents/fast_agent/graph.py`

实现点：

- FastAgent 继承 `BaseGraphAgent`。
- 外层图结构很简单：

```text
START -> fast_agent_node -> END
```

- 外层图不做复杂状态编排，只作为 runtime wrapper。
- 真正的推理由内层 DeepAgents graph 完成。

面试说法：

> 这里是双层图设计：外层 LangGraph 管生命周期和统一入口，内层 DeepAgents 管推理、工具、子 Agent 和 checkpoint。这种分层让 Agent 可插拔。

### 4. FastAgentContext

文件：

- `src/agents/fast_agent/context.py`

实现点：

- 保存 `session_id/agent_id/user_id`。
- 加载基础工具：
  - human tool
  - reveal file/project
  - transfer file/path
  - internal tools
  - env var tools
  - memory tools
  - MCP tools
  - sandbox mcp tools
- 支持 tool filter：
  - `disabled_tools`
  - `disabled_mcp_tools`
- 支持 Skills：
  - user effective skills
  - enabled/disabled skill filtering
- 支持 deferred tool loading：
  - 工具太多时先不给模型全部工具
  - 用 tool search 延迟发现工具

面试说法：

> Context 是 Agent 的依赖装配层。它不直接推理，而是决定这个用户、这个 session、这个 Agent 能看到哪些工具和技能。

### 5. DeepAgents 内层执行器

文件：

- `src/agents/fast_agent/nodes.py`

实现点：

- 使用 `create_deep_agent()` 创建内层 agent。
- 注入：
  - model
  - system prompt
  - backend
  - tools
  - checkpointer
  - store
  - subagents
  - middleware
- 支持 `general-purpose` 子 Agent。
- 支持工具执行和多步任务。

面试说法：

> FastAgent 不只是一次 LLM 调用。它用 DeepAgents 执行多步推理，模型可以调用工具、委派子 Agent，并通过 checkpoint 维持会话状态。

### 6. LLMClient

文件：

- `src/infra/llm/client.py`

实现点：

- 支持 OpenAI-compatible、Anthropic、Google 协议。
- 当前 Docker 模式兜底读取：
  - `LOCAL_LLM_API_BASE`
  - `LOCAL_LLM_API_KEY`
  - `LOCAL_LLM_MODEL`
- 支持模型实例 LRU cache。
- 支持 fallback model、thinking config、provider-specific 参数。

面试说法：

> 我没有把模型调用写死在 Agent 里，而是通过 LLMClient 抽象模型供应商。Agent 只关心拿到一个 LangChain ChatModel。

### 7. MongoDB

用途：

- LangGraph checkpoint
- DeepAgents store
- 后续可扩展用户配置、Skills、模型配置、trace storage

相关文件：

- `src/infra/storage/checkpoint.py`
- `src/infra/storage/mongodb.py`
- `src/infra/storage/mongodb_store.py`

面试说法：

> MongoDB 用于保存 Agent 的长状态，例如 checkpoint 和 store。这样 Agent 可以跨请求维持上下文，而不是每次从零开始。

### 8. Redis

用途：

- 模型配置缓存
- pub/sub invalidation
- 后续可扩展 task queue、distributed cancellation、MCP cache

相关文件：

- `src/infra/storage/redis.py`
- `src/infra/llm/models_service.py`
- `src/infra/pubsub_hub.py`

面试说法：

> Redis 适合放短期、高频、可丢失的数据，比如模型列表缓存、pub/sub 通知和任务状态同步。

### 9. Event Streaming

文件：

- `src/infra/writer/present.py`
- `src/infra/local_task.py`
- `src/api/routes/chat.py`

实现点：

- FastAgent 产生 LangChain/DeepAgents events。
- `AgentEventProcessor` 转换成前端事件。
- `Presenter` 统一生成事件格式。
- `QueuePresenter` 推入本地 SSE queue。
- `GET /api/chat/sessions/{session_id}/stream?run_id=...` 推给前端。
- 同时写入 `run_events` 表，支持历史回放。

面试说法：

> SSE 是实时传输层，run_events 是持久化审计层。实时和历史解耦，前端刷新后仍能查看 run trace。

### 10. Frontend Inspector

文件：

- `frontend/index.html`
- `frontend/app.js`
- `frontend/styles.css`

实现点：

- LambChat-like 三栏工作台：
  - 会话列表
  - 中间聊天区
  - 右侧 runtime inspector
- 展示：
  - run status
  - session/run/user
  - event count
  - tool count
  - live event stream
- 支持：
  - cancel
  - resume
  - status refresh
  - run event replay

面试说法：

> 我把前端设计成操作台，而不是普通聊天框。因为 Agent 产品的核心不是只看最终答案，而是看运行过程、工具调用和失败原因。

## 为什么 FastAgent 不使用 Sandbox

FastAgent 的定位是快速响应：

- 不启动 Daytona/E2B sandbox。
- 减少冷启动和网络依赖。
- 适合轻量问答、工具调用和技能检索。

如果需要文件系统隔离、代码执行、长任务环境，可以再做 SearchAgent/TeamAgent/SandboxAgent。

面试说法：

> FastAgent 是低延迟路径，Sandbox Agent 是高能力路径。不同 Agent 对应不同成本和能力边界。

## 当前实现边界

当前 Docker 版目标是完整拉起 FastAgent 的核心依赖链，但仍保留一些本地化取舍：

- Task backend 当前仍是 local asyncio，不是 ARQ worker。
- Resume 是 skeleton 级别，重放最后用户消息；完整 checkpoint resume 后续可接 `recovery.py`。
- 前端是静态页面，不是 LambChat 的完整 React frontend。
- MCP 默认关闭，避免无配置 MCP 服务拖慢启动。
- Sandbox 默认关闭，因为 FastAgent 本身定位是 no sandbox。

## 面试 60 秒讲法

可以这样讲：

> 我参考 LambChat 重建了一个本地 Agent 平台。FastAgent 采用双层执行架构：外层 LangGraph 统一接入生命周期，内层 DeepAgents 负责多步推理、工具调用、子 Agent 和 checkpoint。基础设施用 Docker Compose 拉起 Redis 和 MongoDB，Redis 负责缓存和 pub/sub，MongoDB 负责 checkpoint 和长期 store。请求进入 FastAPI 后会创建 session 和 run，由 TaskManager 转成后台任务；运行过程通过 Presenter 和 AgentEventProcessor 转换为 SSE 事件，同时落库到 run_events，前端可以实时观察和历史回放。这个设计把模型调用、工具装配、任务生命周期、事件观测和持久化解耦，后续可以平滑扩展到分布式 worker、完整 resume、MCP 和 sandbox。

## 面试深入问题

### 为什么要有 TaskManager？

因为 Agent 运行不是普通 HTTP request-response。它可能很慢、会调用工具、可能被取消、需要恢复和观测。TaskManager 把 Agent 执行抽象成 run lifecycle。

### 为什么要有 Presenter？

Presenter 是后端 runtime 和前端事件协议之间的适配层。Agent 不直接关心 SSE，而是发语义事件。

### 为什么要有 checkpoint？

Agent 的上下文和中间状态需要跨请求保留。checkpoint 让 DeepAgents 可以基于同一个 `thread_id/session_id` 延续对话状态。

### Redis 和 MongoDB 怎么分工？

Redis 放短期、高频、可重建的数据；MongoDB 放长期、结构灵活、需要恢复的数据。

### FastAgent 和普通 Chat API 的区别？

普通 Chat API 是一次模型调用。FastAgent 是一个 runtime：有 persona、tools、skills、subagents、checkpoint、middleware、events、cancel/resume。
