# LocalAgent 三类 Agent Runtime 与数据流

本文说明 LocalAgent 的 Fast、Search、Team 三类 Agent 从用户请求进入系统到前端拿到流式结果的完整运行过程。重点区分四件容易混淆的事：任务状态、LangGraph checkpoint、长期 Memory，以及前端事件流。

## 1. 总体架构

```text
Browser
  | POST /api/chat/stream
  v
FastAPI chat route
  | create Session + Run + user message
  v
LocalTaskManager
  | submit background task / ARQ job
  v
TaskExecutor
  | status, heartbeat, cancellation context, Presenter
  v
Fast / Search / Team outer LangGraph
  | one agent node
  v
DeepAgents inner LangGraph
  | LLM, tools, subagents, middleware, checkpoint, store
  v
Presenter -> MongoDB event history + Redis realtime stream
  v
SSE GET /api/chat/sessions/{session_id}/stream?run_id={run_id}
  v
Browser UI
```

一次用户请求的唯一标识是 `run_id`，会话的长期标识是 `session_id`。一个 Session 可以有多次 Run；恢复任务会创建新的 Run，但继续使用原 Session 的 checkpoint 上下文。

## 2. 四类状态数据的边界

| 数据 | 解决的问题 | 典型内容 | 后端 |
| --- | --- | --- | --- |
| Session / Run | 会话、任务状态和权限归属 | agent_id、user_id、status、team_id、error | MongoDB |
| Checkpoint | 从执行中断处恢复 LangGraph | messages、节点状态、pending tool state、channel versions | MongoDB Checkpointer |
| Store | 跨运行保存键值数据和后端文件 | 虚拟文件、工作区数据、长文本内容 | MongoDB Store 或配置后端 |
| Memory | 跨会话可复用的语义事实 | 用户偏好、项目约束、反馈、参考资料 | `native_memories` + MongoDB Store |
| Event / Trace | 实时展示与历史回放 | 文本增量、工具调用、todo、sandbox、错误 | MongoDB + Redis Stream/PubSub |

不要把它们看成同一个“记忆”。Checkpoint 保存“这次任务执行到哪里”；Memory 保存“以后仍值得知道什么”；Store 是工具与后端的数据层；Event 是给人和前端观察运行过程的日志。

## 3. 公共任务 Runtime

### 3.1 请求进入

入口是 `src/api/routes/chat.py` 的 `POST /api/chat/stream`。

1. 校验当前登录用户。
2. 复用或创建 Session。
3. 创建 Run，记录本次使用的 Agent。
4. 保存用户消息和附件。
5. 若用户文字明确引用图片但未重复提交附件，尝试从当前会话取最近的图片附件。
6. 将显示消息补充用户时区时间，供模型理解“现在”“今天”等相对时间。
7. 调用 `LocalTaskManager.submit(...)`，立即返回 `session_id`、`run_id`、`pending`。

提交接口不直接等待模型回答。前端拿到 `run_id` 后另开 SSE 连接订阅本次运行。

### 3.2 TaskManager 与 TaskExecutor

`LocalTaskManager` 是平台级调度层，负责：

- 建立后台 asyncio Task 或投递 ARQ/Redis 任务。
- 维护 `pending -> starting -> running -> completed/failed/cancelled` 状态机。
- 按 `run_id` 取消任务。
- 用 Redis 锁防止多实例重复恢复同一个失败任务。
- 任务重启或中断时发起 recovery Run。

`TaskExecutor` 是运行执行边界，负责：

1. 设置状态为 `starting`，启动 heartbeat。
2. 创建该 Run 唯一的 Presenter 和 trace。
3. 写入 `TraceContext`，使 `ask_human`、文件工具等可取得 session/run/user 信息。
4. 状态改为 `running`。
5. 调用目标 Agent 的异步事件生成器。
6. 统一保存 Agent 产生的每个事件。
7. 成功、失败、取消后更新 Run/Session，停止 heartbeat，清除取消标记。

### 3.3 SSE 与事件持久化

SSE 地址：

```text
GET /api/chat/sessions/{session_id}/stream?run_id={run_id}
```

运行中事件由 Presenter 写入两条通道：

```text
Agent event
  -> MongoDB: 历史会话、刷新页面后回放
  -> Redis: 当前页面实时消费
  -> SSE: 推送给浏览器
```

常见事件：

```text
user:message
run:status
sandbox:starting / sandbox:ready / sandbox:error
todo:update
tool:start / tool:result / tool:error
message:delta / message:end
checkpoint
run:error / run:done
```

前端的回答文字、绿色工具卡、todo、沙箱状态和可展开的调用详情都应来自事件，而不是解析最终回答文本。

## 4. Fast Agent Runtime

主要实现：

- `src/agents/fast_agent/graph.py`
- `src/agents/fast_agent/context.py`
- `src/agents/fast_agent/nodes.py`

外层图只有一条边：

```text
START -> fast_agent_node -> END
```

外层 Graph 不保存 checkpoint；真正的消息和执行状态由内层 DeepAgents 图保存，避免两个 Graph 对同一个 `thread_id` 写入冲突。

### Fast 数据流

```text
TaskExecutor
  -> FastAgent._stream
  -> FastAgentContext.setup
  -> LLMClient.get_model
  -> PersistentBackend + Store + MongoDB Checkpointer
  -> create_deep_agent
  -> inner_graph.astream_events
  -> AgentEventProcessor / Presenter
  -> SSE
```

### FastContext 加载内容

Fast 不申请远程 Sandbox，但仍会加载：

- `human`：向用户补问。
- `reveal_file`、`reveal_project`：暴露可交付文件/项目。
- `transfer_file`、`transfer_path`：在持久层、虚拟工作区之间传输。
- internal tools：系统登记的内部能力。
- env var tools：让模型安全获取已配置变量的“是否可用/变量名”能力，而不是直接暴露 secret。
- Memory tools：`memory_retain`、`memory_recall`、`memory_delete`。
- Skills：加载元数据和文件说明，整理后进入系统上下文。
- 用户 MCP 工具：首次实际需要工具集时才初始化。

### Fast 的工具加载

Fast 的基础工具和 Skill 在 Context setup 时准备。MCP 则采用 lazy loading：第一次执行 `context.get_tools()` 时，读取当前用户启用的 MCP 配置、连接 server、获取 `tools/list`、过滤数据库禁用项和用户禁用项。

若 MCP 工具总数超过 `DEFERRED_TOOL_THRESHOLD`，不会把所有 schema 都放进模型上下文，而是创建 `DeferredToolManager`，只暴露工具搜索入口。模型先调用 `tool_search`，命中后将目标 MCP 工具加载到当前会话工具集；已发现工具名会持久化，下一轮可恢复。

### Fast 的 LLM 与流式结果

`LLMClient.get_model(...)` 将不同供应商 API 差异收敛到同一个 LangChain 模型接口。模型配置决定 model、base URL、API Key、thinking、vision、图片 URL 是否转 data URL 以及 fallback model。

Fast 用 `inner_graph.astream_events(..., version="v2")` 获取 DeepAgents 的底层事件。`AgentEventProcessor` 将 LangGraph/LC 事件转换为 Presenter 可持久化的文本、工具、todo、子 Agent 事件；不直接把模型响应一次性返回。

## 5. Search Agent Runtime

主要实现：

- `src/agents/search_agent/graph.py`
- `src/agents/search_agent/context.py`
- `src/agents/search_agent/nodes.py`

Search 与 Fast 同样是“一个外层节点 + 一个内层 DeepAgents 图”，但它增加远程隔离 Sandbox，因此适合搜索、代码执行、文件生成、网页项目和复杂工具任务。

### Search 数据流

```text
TaskExecutor
  -> SearchAgentContext.setup
  -> sandbox_manager.get_or_create(session_id, user_id)
  -> sandbox:starting / sandbox:ready
  -> CompositeBackend + Store + Checkpointer
  -> DeepAgents tool loop
  -> sandbox / MCP / internal tools
  -> auto reveal final paths
  -> Presenter / SSE
```

### Sandbox 生命周期

Search 调用 `get_session_sandbox_manager().get_or_create(session_id, user_id)`。同一用户的同一会话通常复用同一个 Sandbox 和 `work_dir`，以便多轮任务持续读取此前生成的文件；换 Session 或手动 reset 才会得到新环境。

Sandbox 初始化会先发 `sandbox:starting`，成功后发：

```json
{
  "event": "sandbox:ready",
  "data": {
    "sandbox_id": "...",
    "work_dir": "/home/daytona/..."
  }
}
```

模型只可把文件写入 Sandbox 的 `work_dir`，而浏览器不能直接访问 `/home/daytona/...`。交付时必须经过 `reveal_file` 或 `reveal_project`：runtime backend 下载文件内容，上传/注册为 LocalAgent artifact，产生应用内 URL，再由前端展示链接或预览。

Search 在最终答案中检测到疑似 Sandbox 文件路径时，还会尝试自动补一次 reveal；这是防止模型忘记交付工具的兜底，正常流程仍应由模型主动调用 reveal。

### Search 的 Middleware 顺序

Search 的中间件把动态能力组织为一条链：

```text
retry/fallback
  -> tool result binary handling
  -> image URL to base64 (需要视觉时)
  -> system sections: persona + skills + memory + attachments
  -> sandbox MCP / env variable prompt
  -> memory index
  -> deferred tool search
  -> prompt caching
```

这里的顺序有工程意义：稳定提示词先放，当前用户/当前沙箱等动态片段后放，最后插 cache marker，以提升支持 KV Cache 的模型命中率。

## 6. Team Agent Runtime

主要实现：

- `src/agents/team_agent/graph.py`
- `src/agents/team_agent/context.py`
- `src/agents/team_agent/nodes.py`
- `src/infra/team/manager.py`
- `src/infra/tool/team_tool.py`

Team Agent 的主模型是 Router/Synthesizer，不应亲自完成全部工作。它负责规划、调用 `task` 分发成员子任务、收集 handoff、校验交付并输出最终答案。

### Team 从哪里来

Team 是 MongoDB 中持久化的配置，不是每个请求写死的固定角色。它保存：

```text
Team:
  name / description / avatar / tags
  team_instructions
  default_member_id
  starter_prompts
  members[]

Member:
  member_id
  persona_preset_id
  agent_id (可选)
  model_id (可选)
  role_name / role_avatar / role_instructions
  enabled / position
```

运行时若请求带 `team_id`，`TeamManager.resolve_team_for_runtime(...)` 会按 `owner_user_id` 校验归属、只保留启用成员，并校验其 persona 仍然可用。

模型也可以使用 `search_persona_presets`、`create_agent_team` 创建或更新可复用 Team。新 Team 被持久化，后续请求需要明确选择/传入它才会稳定复用。

### Team 多 Agent 运行

```text
用户请求
  -> Team Router
  -> write_todos 生成总计划
  -> task(member A, subtask A)
  -> Member A 深度执行并返回 handoff
  -> task(member B, subtask B)
  -> Member B 深度执行并返回 handoff
  -> Router 汇总/质检/最终回答
```

Team 节点会遍历 `team.active_members`，为每个成员构建 DeepAgents SubAgent。每个成员可以有不同的 Persona、角色说明、Skill、模型配置和 agent mode；但 Team member 不能再使用 `team` 模式，以避免递归建团队。

所有成员共享本次 Team Agent 的 Store、Checkpointer 与 Sandbox runtime。角色差异来自 prompt 和可选模型覆盖，不是彼此独立的 Web 服务或独立会话。

仅配置 Team 不代表已经发生协作。如果 Router 没有调用 DeepAgents 的 `task` 工具，而是直接调用图片生成或文件工具，实际仍是单模型完成任务。这是检查 Team 是否“真的工作”的关键：应看到 `task`、`subagent`、成员工具调用和 handoff 相关事件。

## 7. Memory Runtime

三类 Agent 共用一套 Memory 机制。

### 运行前：Memory Index

`MemoryIndexMiddleware` 根据 user_id 查找近期/相关记忆，把简短索引写入系统提示词。索引只用于提醒模型可能有相关信息，不直接把全部长期记忆塞进上下文。

### 运行中：模型按需检索或写入

- `memory_recall(query)`：搜索相关长期记忆并返回完整内容。
- `memory_retain(...)`：保存高价值事实，含 title、summary、context、tags；会做长度、重复、临时信息等校验。
- `memory_delete(memory_id)`：删除记忆。

### 运行后：自动捕获

任务结束后调用 `schedule_auto_memory_capture(user_id, user_input)`。它是后台任务，不阻塞本轮回答：

```text
用户输入
  -> 压缩/截断
  -> per-user lock + Redis distributed lock
  -> 记忆分类模型判断是否具有长期价值
  -> 去重、合并或 retain
  -> MongoDB native_memories + Store content
```

自动捕获的目标是“用户长期偏好、项目约束、稳定反馈”，不是把所有聊天内容都当 Memory 保存。

## 8. Checkpoint、恢复与历史

内层 DeepAgents 图使用：

```python
inner_checkpointer = await get_async_checkpointer(thread_id=session_id)
```

默认优先 MongoDB Checkpointer，异常时退回进程内 MemorySaver。Checkpoint 记录 LangGraph 的 channel state，尤其包括：

- 当前 `messages`。
- 工具调用及工具结果。
- 状态 reducer 合并后的消息状态。
- 节点执行版本、channel version 和 checkpoint metadata。
- 尚未完成的图执行上下文。

下一轮请求使用相同 `session_id` 作为 `thread_id`，只传入本轮新的 `HumanMessage`。LangGraph 从 checkpoint 自动读取历史，而不是由 LocalAgent 手工把全部历史消息重新拼接进 prompt，这能避免重复消息和超大上下文。

恢复任务时系统创建新 run_id 以保留审计历史，但仍沿用原 session_id/thread_id，所以新的恢复消息会进入已有 checkpoint 状态。恢复不是回放旧事件，也不保证能重做已经发生在外部系统的副作用；工具的幂等性仍是工程风险。

## 9. 面试表达

可以这样概括项目设计：

> 我将 Agent 分为执行内核与平台运行时两层。DeepAgents/LangGraph 负责单次推理中的状态图、工具循环、todo 和子 Agent 调度；平台层负责会话、Run、取消恢复、MongoDB checkpoint/store、Redis 事件流、SSE、模型供应商适配、MCP、Skills、Sandbox 和可观测性。这样 Agent 能力和生产运行问题可以分别演进。

三个 Agent 的定位：

| Agent | 定位 | 适用任务 |
| --- | --- | --- |
| Fast | 低开销通用对话和轻量工具 | 问答、总结、简单 Skill/MCP 请求 |
| Search | 带远程隔离工作区的执行型 Agent | 搜索、代码、文件、网页、复杂工具链 |
| Team | Router 驱动的多角色协作 Agent | 可拆分、需要多个专业视角的复杂任务 |

最重要的工程结论是：多 Agent 不是“同时跑多个模型”这么简单，而是需要持久化角色配置、Router 的任务拆解、明确的子任务协议、共享或隔离的工作区策略、可追踪事件，以及对重复执行和恢复副作用的控制。

## 10. 关键源码入口

- `src/api/routes/chat.py`：请求、Run 创建、SSE。
- `src/infra/task/manager.py`：提交、取消、恢复、状态查询。
- `src/infra/task/executor.py`：执行生命周期、Presenter、heartbeat。
- `src/infra/writer/present.py`：事件生成与持久化。
- `src/agents/fast_agent/nodes.py`：Fast 内层 DeepAgents runtime。
- `src/agents/search_agent/nodes.py`：Search 的 Sandbox、DeepAgents、auto reveal。
- `src/agents/team_agent/nodes.py`：Team Router 与成员 SubAgent 构建。
- `src/infra/storage/checkpoint.py`：MongoDB/PostgreSQL/MemorySaver checkpointer。
- `src/infra/memory/tools.py`：Memory 工具与后台自动捕获。
- `src/infra/tool/deferred_manager.py`：延迟工具加载与已发现工具恢复。
