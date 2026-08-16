# LocalAgent 对齐 LambChat 当前说明

本文记录当前 LocalAgent 为了复刻 LambChat 效果已经补齐的核心链路，以及仍然需要注意的差异。面试讲解时建议按“任务运行时数据流 + Agent 分层 + 工程化能力”来讲。

## 当前三类 Agent

- `fast`：快速对话 Agent。定位是低延迟问答，不主动创建 sandbox，适合普通对话、总结、轻量工具调用。
- `search`：主力工程化 Agent。默认已切到 `LOCAL_SEARCH_AGENT_RUNTIME=deepagents`，走 LangGraph + DeepAgents + tool timeline + sandbox + checkpoint/store + artifact reveal，是最接近 LambChat 演示效果的 Agent。
- `team`：团队协作入口。保留 LambChat 的 TeamAgent 方向，用于多角色规划、分工和后续多 Agent 协作扩展。

## SearchAgent 运行时数据流

```text
用户发送消息
-> /api/chat/stream 创建 session/run
-> LocalTaskManager 写入 run/session metadata
-> QueuePresenter 建立 SSE 事件桥
-> SearchAgent graph 启动
-> SearchAgentContext 加载基础工具、Skills、MCP deferred tools
-> 如果 ENABLE_SANDBOX=true，SessionSandboxManager 创建或复用 Daytona/E2B work_dir
-> DeepAgents create_deep_agent 编译内层 graph
-> LangGraph checkpointer 使用 thread_id=session_id 写入 MongoDB checkpoints
-> MongoDBStore 作为 DeepAgents store 写入长期 KV 状态
-> Agent 通过 write_todos、tool:start/tool:result、sandbox:ready、message:chunk 持续发事件
-> reveal_project 返回 project_reveal manifest
-> 前端识别 tool:result.result，生成“打开预览”卡片
-> done/error 结束 run，状态写回 MongoDB
```

## 本次对齐重点

- SearchAgent 默认改为 `deepagents`，不再默认走轻量 httpx skeleton。
- `requirements.txt` 补齐 DeepAgents/LangGraph/MongoDB checkpointer/Redis/arq/LangChain provider 依赖。
- DeepAgents 初始化失败时不再静默 fallback 到轻量 Agent。显式配置 `deepagents` 就暴露真实错误，避免假成功。
- `LLMClient` 增加 `LOCAL_LLM_*` 兜底。没有模型配置库或模型配置查询失败时，DeepAgents 仍可使用 `.env` 或用户设置里的 OpenAI-compatible base URL、API key、模型名。
- `QueuePresenter` 会从 `sandbox:ready/error` 事件回写 runtime snapshot，前端面板能看到真实 sandbox 状态。
- 前端工具时间线兼容 LambChat/DeepAgents 的 `tool` 字段，不只读本地 skeleton 的 `name` 字段。
- 前端 artifact 卡片兼容 DeepAgents 的 `project_reveal` manifest，从 `tool:result.result.files[entry].url` 生成预览入口。
- 恢复任务仍然创建新 recovery run，但保留 `resumed_from_run_id`，并复用同一个 `session_id` 作为 LangGraph `thread_id`，这和 LambChat 的恢复模型一致。

## Checkpoint 和恢复怎么讲

LambChat 的关键不是“失败后继续使用同一个 run_id”，而是“新 run 能不能拿到旧 graph 的状态”。LocalAgent 当前做法是：

- run 开始时写 `current_run_id`、`task_status` 到 session metadata。
- 本地轻量路径会额外写 `local_run_checkpoints` 和 `local_run_store`。
- DeepAgents 路径会通过 LangGraph checkpointer 把 messages、tool call 中间状态、graph channel values 写入 MongoDB `checkpoints`。
- 恢复时创建新的 recovery run，并记录 `resumed_from_run_id`。
- SearchAgent 使用同一个 `session_id` 作为 `thread_id`，所以 DeepAgents 可以从同一个 LangGraph checkpoint 线程继续拿历史状态。
- 远程 sandbox 按 user/session 复用，已生成文件仍在 Daytona/E2B `work_dir`，恢复时可以继续检查和 reveal。

面试表达：

```text
我的恢复设计不是简单重放最后一条 prompt，而是把失败 run 作为 source run，创建一个 recovery run，并用 resumed_from_run_id 做血缘关系。DeepAgents 路径下，session_id 就是 LangGraph thread_id，MongoDB checkpointer 保存 graph state，所以新 run 可以拿到旧 run 的 messages/tool state；同时 sandbox work_dir 复用，文件产物不会因为重启而丢。
```

## Sandbox 是否对齐

当前 SearchAgent 的目标路径是 LambChat 风格的远程隔离环境：

- `ENABLE_SANDBOX=true`
- `LOCAL_SEARCH_SANDBOX_BACKEND=remote`
- `SANDBOX_PLATFORM=daytona` 或 `e2b`
- 配置对应 `DAYTONA_API_KEY` 或 `E2B_API_KEY`

如果远程 sandbox 创建成功，Agent 在隔离 work_dir 里创建文件、执行命令、生成网页。`reveal_project` 会把项目 manifest 返回给前端，前端展示预览卡。

如果显式配置 `remote` 但凭证或网络错误，应该返回真实错误，不应该假装 fallback 成本地 sandbox。这样更符合工程可观测性，也方便定位 Daytona/E2B 配置问题。

## MCP 和 Skills

- Skills 是 prompt 级能力注入。设置页导入/启用 skill 后，运行时通过 `build_skills_prompt` 整理成 system prompt section，不是每次都把所有文件暴力塞给模型。
- MCP 是工具级能力扩展。LocalAgent 支持用户设置 MCP，并在运行时转成可调用工具。
- LambChat 的 deferred tool loading 思路是：先给模型一个“可搜索工具目录”，真正需要时再通过 `search_tools` 加载具体 MCP tool schema，避免一次性把所有工具 schema 塞进上下文。
- SearchAgent 的 DeepAgents 路径保留了 `ToolSearchMiddleware`、`ToolSearchTool`、`DeferredToolManager` 这条设计。

## 事件驱动前端

后端不是等任务结束后一次性返回，而是持续发 SSE：

- `metadata`：session/run/trace 信息。
- `message:chunk`：模型 token 流。
- `todo:updated`：计划步骤更新。
- `tool:start` / `tool:result` / `tool:error`：工具调用生命周期。
- `sandbox:starting` / `sandbox:ready` / `sandbox:error`：sandbox 生命周期。
- `token:usage`：token 统计。
- `done` / `error`：终态。

前端把这些事件投影成聊天流、绿色执行块、tool timeline、checkpoint/store 状态、sandbox 面板和 artifact 预览卡。这就是 LambChat 演示效果的核心，不只是“聊天页面美化”。

## 仍需注意的差异

- 当前默认 `TASK_BACKEND=local`，不是 LambChat 完整 arq 分布式队列。Redis 已补依赖和配置，但如果要完全分布式，需要把 Docker 默认改为 `TASK_BACKEND=arq` 并启动 worker。
- 前端预览当前以“打开预览”链接为主，没有完整 Sandpack 文件树、内嵌 iframe、多版本 diff。
- sandbox 命令输出还不是逐行 stdout/stderr 实时流，主要是工具结束后返回结果。
- 图片生成工具已预留配置，但如果要达到 LambChat 演示里的多图并发生成，需要接入稳定 image generation tool，并把图片写入 sandbox/artifact。
- 部分从 LambChat 复制来的注释存在编码显示问题，后续可以做一次独立的文案和注释清理，不影响主运行链路。

