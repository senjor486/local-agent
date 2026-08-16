# LocalAgent 对齐 LambChat 的核心要点

本文档说明当前 LocalAgent 如何向 LambChat 的工程结构靠拢，以及面试时应该怎么讲。重点是三类 Agent、运行时控制、事件流、checkpoint/store、sandbox、MCP/Skills 和用户级模型配置。

## 1. Agent 收敛为三类

当前前端只暴露 LambChat 风格的三类 Agent：

- `Fast Agent`：默认快速助手，适合低延迟问答和轻量工具调用。
- `Search Agent`：检索型 Agent，负责历史会话检索、run 事件分析、项目文件搜索、sandbox 工作区文件操作。
- `Team Agent`：团队协作型 Agent，本地模式先做规划和角色拆解，后续可扩展为真实多子 Agent 调度。

三类 Agent 的区别可以这样讲：

- `Fast Agent`：低延迟、少步骤、直接回答。适合普通问答、轻量工具调用、解释项目结构。它不主动启用 sandbox，是最接近 LambChat 默认助手的路径。
- `Search Agent`：检索和证据优先。适合查历史会话、查 run events、查项目文件、检查工具调用、使用本地 sandbox 文件边界。它强调“先检索再回答”，更适合排障、审计和研究任务。
- `Team Agent`：规划和协作入口。当前本地实现先模拟多角色分工，把复杂任务拆成专家职责；后续可以接 DeepAgents/subagent，把规划变成真实多 Agent 执行。

之前的 `coder/research/interview` 只是学习演示 profile，不属于 LambChat 的核心 Agent 形态，现在已经从本地 catalog 移除，避免架构叙事混乱。

## 2. 用户级 LLM 设置

前端新增了设置页入口，可以配置：

- 多个 LLM 模型配置：每个配置包含名称、Base URL、API Key、模型名、启用状态。
- 可以把某个启用模型设为默认；运行时优先使用默认启用模型。
- 如果没有配置多模型 profile，会回退旧的单模型字段，再回退 `.env`。
- MCP Server 列表，可以添加、启用/禁用、删除。
- Skills 列表，可以导入 skill 文件、启用/禁用、删除。

后端新增 `/api/settings`：

- `GET /api/settings`：读取当前用户配置，API Key 只返回是否已设置，不明文回显。
- `PUT /api/settings`：保存当前用户配置。API Key 留空时保留旧值，避免误清空。
- `GET /api/settings/llm-profiles`：列出当前用户保存的模型配置，API Key 只返回是否已设置。
- `POST /api/settings/llm-profiles`：添加一个模型配置。
- `PATCH /api/settings/llm-profiles/{profile_id}`：启用或禁用模型配置。
- `POST /api/settings/llm-profiles/{profile_id}/activate`：设为默认模型。
- `DELETE /api/settings/llm-profiles/{profile_id}`：删除模型配置。
- `GET /api/settings/mcp`：列出当前用户 MCP servers。
- `POST /api/settings/mcp`：添加一个 MCP server。
- `PATCH /api/settings/mcp/{server_id}`：启用或禁用 MCP server。
- `DELETE /api/settings/mcp/{server_id}`：删除 MCP server。
- `GET /api/settings/skills`：列出当前用户 Skills。
- `POST /api/settings/skills`：导入一个 Skill 文件。
- `PATCH /api/settings/skills/{skill_id}`：启用或禁用 Skill。
- `DELETE /api/settings/skills/{skill_id}`：删除 Skill。

本地 LLM 调用顺序：

```text
用户设置里的 LLM 配置
  -> 如果为空，回退 .env 的 LOCAL_LLM_API_BASE / LOCAL_LLM_API_KEY / LOCAL_LLM_MODEL
  -> httpx 调用 OpenAI-compatible /chat/completions
```

这点很重要：现在不是所有用户共用同一个 `.env` 模型配置，而是支持每个登录用户配置自己的模型网关。

## 3. Search Agent 与 LambChat 的对齐点

LambChat 的 SearchAgent 不是简单搜索框，而是“检索 + 工具 + sandbox + skills + MCP”的执行型 Agent。

当前 LocalAgent 已实现的本地可运行能力：

- `search_sessions`：搜索当前用户的历史会话和消息。
- `inspect_run_events`：查看 run 事件，解释工具调用、状态变更和错误。
- `search_project_files`：在项目根目录内搜索代码和文档。
- `sandbox_status`：查看本地 sandbox 状态。
- `sandbox_list_files`：列出 sandbox 文件。
- `sandbox_read_file`：读取 sandbox 文件。
- `sandbox_write_file`：写入 sandbox 文件。
- `sandbox_search_files`：搜索 sandbox 内文件。

需要诚实说明的边界：

- 本地模式的 sandbox 是 `workspace/sandboxes/{user_id}/{session_id}` 文件系统边界。
- 它能限制文件工具访问范围，但不是 Daytona/E2B 级别的进程隔离。
- 真正的 LambChat 远程 sandbox 路径仍在 `src/agents/search_agent` 的 DeepAgents 实现中。
- 当模型网关兼容 OpenAI SDK/LangChain 后，可以用 `LOCAL_SEARCH_AGENT_RUNTIME=deepagents` 和 `ENABLE_SANDBOX=true` 进入真实 DeepAgents SearchAgent。

## 4. TaskManager 是运行时控制平面

`LocalTaskManager` 是本项目的 Agent runtime 控制平面，职责包括：

- 接收 chat 请求后创建 run。
- 用 `asyncio.Task` 后台执行 Agent。
- 管理状态：`pending -> running -> completed / failed / cancelled`。
- 支持 cancel：取消正在运行的 task，并写入 cancelled 事件。
- 支持 resume：从失败或取消的 run 中找到最近用户消息，创建新 run 重新执行。
- 维护内存事件队列，让 SSE 可以实时推送。
- 把事件写入 MongoDB `local_run_events`，用于历史回放和前端 runtime 面板。

面试表达：TaskManager 把模型调用从 HTTP 请求生命周期中解耦出来，使 Agent 成为可观察、可取消、可恢复的后台任务，而不是一次普通接口调用。

## 5. Presenter + SSE 事件流

事件流链路：

```text
Agent
  -> tool/status/message events
  -> QueuePresenter.save_event
  -> MongoDB local_run_events
  -> asyncio queue
  -> SSE StreamingResponse
  -> 前端 Tool Timeline / Trace / Runtime Panel
```

事件类型包括：

- `metadata`：session/run 基础信息。
- `task:status`：任务状态。
- `message:chunk`：模型回复分片。
- `tool:start` / `tool:result` / `tool:error`：工具调用生命周期。
- `sandbox:starting` / `sandbox:ready` / `sandbox:error`：sandbox 生命周期。
- `done` / `error` / `task:cancelled`：终止事件。

这就是事件驱动架构：后端不直接控制 UI，而是持续发布事件；前端订阅事件并渲染不同面板。

## 6. Checkpoint / Store / Events 的区别

- `run_events`：事件日志，用来审计、回放和展示 timeline。
- `checkpoint`：可恢复状态快照，用来恢复 LangGraph/Agent 执行状态。
- `store`：长期 KV 记忆，用来保存跨 run 的信息。

当前状态：

- 本地 runtime 会把轻量 checkpoint/store 写入 MongoDB，用于展示和工程骨架。
- 真实 DeepAgents runtime 会使用 LangGraph checkpointer/store。
- 本地 resume 当前是“重新提交最近用户消息”，不是完整 LangGraph 节点级恢复。

面试时要讲清楚：事件日志不是 checkpoint。事件日志告诉你发生过什么，checkpoint 才能让图从中间状态继续。

## 7. MCP / Skills 的当前实现

前端设置页已经改成独立页面，交互更接近 LambChat：

- 点击左下角用户按钮进入菜单，再选择“用户设置”或“退出账号”；rail 上不再保留独立 `R/S` 按钮。
- LLM 面板保存用户自己的模型网关。
- MCP 面板点击 `Add MCP` 添加 server，填写 name、command、args、env JSON，并可勾选 enabled。
- MCP 导入形式已改成 LambChat/Claude Desktop 常见配置形态：粘贴 `{"mcpServers": {"serverName": {"command": "...", "args": [], "env": {}}}}`。
- LambChat 的普通用户 MCP transport 对齐为 `sse` / `streamable_http`；`url` 配置会自动按 `streamable_http` 处理。命令型 stdio MCP 在 LambChat 中属于 `sandbox` 路径，通常通过 sandbox/mcporter 管理。
- 高德官方 MCP 推荐使用 Streamable HTTP：`{"mcpServers":{"amap-maps-streamableHTTP":{"url":"https://mcp.amap.com/mcp?key=你的高德Key","type":"streamableHttp"}}}`。如果只填 `url`，LocalAgent 会默认按 `streamable_http` 处理。
- MCP server 可以在列表中直接启用/禁用或删除。
- Skills 面板点击 `Import Skill` 导入 skill 文件，填写 name、description，并可勾选 enabled。
- Skill 可以在列表中直接启用/禁用或删除。
- Runtime 面板会展示当前用户的 MCP/Skills 配置状态、MCP 已加载服务、MCP 工具数量和加载错误。

当前边界：

- LLM 设置已经实际参与模型调用。
- Skills 设置已经实际参与本地 LLM 上下文组织。
- MCP 设置已经实际接入本地 `httpx` runtime：每次 run 开始时按需读取当前用户启用的 MCP servers，使用 `langchain-mcp-adapters` 启动/连接 MCP server，发现工具后转换成 OpenAI-compatible `tools` schema，一起发送给 LLM。
- MCP 工具名会统一转换成 `mcp__server__tool` 形式，避免和本地工具重名；模型返回 `tool_calls` 后，TaskManager 会区分本地工具和 MCP 工具并执行，结果写入 `tool:start` / `tool:result` / `tool:error` 事件。
- 这已经是真实 MCP lazy load：只有本次 run 需要构造工具列表时才加载 MCP，而不是应用启动时全局启动所有 server。
- 当前还没有实现 LambChat 的 deferred tool loading 阈值策略；如果 MCP 工具很多，后续应只暴露 `tool_search`，让模型按需检索和加载候选工具。
- Skill 已改成更接近 LambChat 的 progressive disclosure：prompt 只暴露 `/skills/{name}/SKILL.md` 和说明，模型需要通过 `list_skills` / `read_skill_file` 读取启用 Skill 的正文。

### LambChat 的 Skill 如何进入上下文

LambChat 的核心形式是 progressive disclosure：

- Skill 不是把所有文件都无脑塞进 prompt。
- 系统先把可用 skill 列表整理成 prompt section。
- 每个 skill 以名称、描述和虚拟路径暴露，例如 `/skills/{skill_name}/SKILL.md`。
- 模型判断任务匹配某个 skill 后，再通过文件工具读取对应 `SKILL.md` 或相关文件。
- 在 sandbox 场景下，如果 skill 里有脚本，需要先通过 transfer 工具复制到 sandbox workspace 再运行。

当前 LocalAgent 的本地 httpx runtime 做了折中对齐：

- 导入 Skill 时保存 `name / description / filename / content / enabled`。
- 每次本地 LLM 调用前，读取当前用户启用的 skills。
- 生成 LambChat 风格的 `## Skills` prompt section。
- 暴露 `/skills/{name}/SKILL.md` 虚拟路径说明。
- 由于本地 runtime 还没有完整 `/skills/` 文件工具，所以会把已启用 Skill 的 `SKILL.md` 内容一并注入 system message。

这意味着当前已经不是“只展示 skill”，而是能影响模型回答；但和 LambChat 完整版本相比，还缺少按需读取 skill 文件的工具链和真正的 progressive disclosure 延迟加载。

后续增强路径：

- 当工具数量超过阈值时启用 deferred tool loading，只暴露 `tool_search`。
- 把 enabled skills 进一步升级成 DeepAgents 文件后端里的真正 `/skills/` 虚拟文件系统，目前本地 httpx runtime 用 `read_skill_file` 工具模拟。
- 为 MCP 增加工具级 enable/disable、quota、缓存失效和跨 worker 共享连接池。

### 如何确认一次请求是否真的调用 MCP

- 先在设置页添加并启用 MCP server，例如 LambChat/Claude Desktop 风格的 `mcpServers` JSON。
- 发送一个明确要求使用该 MCP 能力的问题，例如“用高德 MCP 查询北京到上海的路线”，不要只问普通闲聊。
- 运行时面板的 MCP 区域应显示 `loaded`、服务名和工具数量；如果显示 `load_failed` 或错误信息，说明 MCP server 没有成功启动或工具发现失败。
- Tool Timeline 中如果出现 `mcp__server__tool` 形式的工具名，并且事件数据里 `source: "mcp"`，说明模型确实选择并调用了 MCP 工具。
- 如果 MCP 已加载但没有工具调用，通常不是后端没接上，而是模型判断不需要工具；可以在提示词中明确要求“必须调用 MCP 工具后再回答”。

## 8. Redis / MongoDB 的职责

MongoDB 当前已经实际使用：

- 本地 checkpoint 写入 `local_run_checkpoints`。
- 本地 store 写入 `local_run_store`。
- DeepAgents 路径可用于 LangGraph checkpoint/store。

Redis 当前主要作为 LambChat 工程依赖骨架：

- 可用于任务队列。
- 可用于 cancel pub/sub。
- 可用于 SSE replay cache。
- 可用于分布式 worker 协调。

当前 Docker 默认 `TASK_BACKEND=local`，所以 Redis 还不是核心执行路径。面试时不要夸大成“已经完整分布式任务队列”，应该说“依赖已拉起，架构预留，默认本地 task backend”。

## 9. 面试可讲的核心亮点

- Agent catalog 收敛为 Fast/Search/Team，和 LambChat 的产品心智一致。
- Settings 是独立页面，不再是临时弹窗；LLM、MCP、Skills 按 LambChat 的用户设置思路拆分管理。
- 运行时不是简单 chat API，而是 TaskManager 管理的异步任务。
- 事件流用 Presenter 统一出口，SSE 推给前端，前端可视化 tool timeline、checkpoint、MCP、Skills、sandbox。
- 用户级 LLM 设置让多用户可以使用不同模型网关。
- SearchAgent 本地实现了检索工具和 sandbox 文件边界，真实远程 sandbox 通过 DeepAgents 路径保留。
- checkpoint/store/events 被明确分层，便于扩展 LangGraph 恢复能力。

一句话总结：

```text
LocalAgent 是一个按 LambChat 思路搭建的 Agent Runtime：三类 Agent 负责不同任务形态，TaskManager 管理异步执行，Presenter/SSE 输出事件流，MongoDB 承担 checkpoint/store，前端设置页管理用户级模型/MCP/Skills，SearchAgent 具备本地 sandbox 边界并保留 DeepAgents 远程 sandbox 扩展路径。
```
