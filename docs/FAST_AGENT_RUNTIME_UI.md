# FastAgent Runtime 工作台说明

## 这次补了什么

前端现在不是只展示最终回答，而是一个面向 Agent 调试和面试展示的运行时工作台：

- **Runtime**：查看 session、run、执行模式、事件数、工具调用数。
- **Tool Timeline**：把 `tool:start`、`tool:result`、`tool:error` 聚合成工具调用时间线，并支持 SSE 实时更新和历史回放。
- **Checkpoint**：展示 checkpoint backend、thread id、MongoDB 连接状态、观测到的 checkpoint 数量。DeepAgents 路径统计 LangGraph `checkpoints` 集合；本地 fallback 路径写入 `local_run_checkpoints`。
- **Store**：Checkpoint 面板同时展示 MongoDB store 记录数量。DeepAgents 路径使用 LangGraph `store` 集合；本地 fallback 路径写入 `local_run_store` 保存 run 级事实。
- **Skills**：展示 Skills 开关、已加载数量和状态。当前本地 skeleton 没有加载真实 Skills 时显示 `0 loaded / not_loaded`。
- **MCP**：展示 MCP 是否开启、是否真正加载以及工具数量。MCP 配置存在不等于某次 run 已经连接 MCP server。
- **Sandbox**：展示 sandbox 平台和 active 状态。FastAgent 是 no-sandbox 路径，会显示 `not_supported_by_fast_agent`。

后端新增接口：

```text
GET /api/chat/runs/{run_id}/runtime
```

接口把持久化的 `run_events` 聚合成 UI 需要的诊断快照。这样前端不需要根据事件名称自行推断工具是否完成，也能在刷新页面后恢复时间线。

## 一次请求的工程链路

```text
Browser
  -> POST /api/chat/stream
  -> SessionService 创建 session/run/message
  -> LocalTaskManager.submit 创建后台 asyncio task
  -> FastAgent 或 LocalSkeletonAgent
  -> LLM 调用 / tool calling
  -> QueuePresenter 统一事件格式
  -> SSE 实时推送 + MongoDB local_run_events 持久化
  -> MongoDB runtime checkpoint/store 写入
  -> /runtime 聚合诊断快照
  -> 前端 inspector 面板
```

## 面试讲法

可以这样描述：

> 我没有把 Agent 当成一次普通的 chat completion，而是把它建模成可观测的 run。TaskManager 负责 run lifecycle，Presenter 负责把模型、工具和 Agent runtime 的异构事件转换成统一事件协议，SSE 用于低延迟实时展示，run_events 用于历史回放和审计。前端进一步把事件投影为工具时间线、checkpoint、Skills、MCP 和 sandbox 面板，因此最终答案和执行过程是分离的。

关键工程化知识：

1. **生命周期管理**：`pending -> running -> completed/failed/cancelled`，取消使用 `asyncio.Task.cancel()`，恢复通过新 run 重放最近一条用户消息。
2. **事件驱动架构**：Agent 不直接操作前端，而是产生语义事件；Presenter 是 runtime 与 UI 协议之间的适配层。
3. **实时与持久化分离**：SSE 解决实时性，MongoDB 解决可恢复性和审计，两者互相补充。
4. **配置事实与运行事实分离**：`ENABLE_MCP=true` 只能说明配置打开，不能说明 MCP 已连接；UI 同时展示 enabled、loaded、tool_count。
5. **能力边界清晰**：FastAgent 选择 no-sandbox 低延迟路径；Daytona/E2B 代码存在，但只有 sandbox-capable agent 真正接入 backend 后才能称为沙盒执行。

## 当前实现边界

- 本地 TaskManager 仍是单进程 `asyncio`，不是生产级分布式 worker。
- resume 目前是 skeleton：创建新 run 并重放最后一条用户消息，不是从 DeepAgents checkpoint 精确恢复执行栈。
- `CHECKPOINT_BACKEND=mongodb` 表示依赖配置已准备好。Docker MongoDB 启动后，新 run 会写入 `local_run_checkpoints/local_run_store`；DeepAgents 成功运行时还会写入 LangGraph `checkpoints/store`。
- Docker Compose 默认关闭 MCP 和 sandbox；需要真实 MCP server、Daytona/E2B 凭证以及对应 Agent backend 才能启用。
