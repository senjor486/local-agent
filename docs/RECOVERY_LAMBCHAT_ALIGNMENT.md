# Recovery / Resume 对齐说明

LocalAgent 现在的恢复逻辑已经从“重放最后一条用户消息”改成了更接近 LambChat 的 recovery run。

## 当前数据流

```text
run 开始
-> local_runs.metadata 写入 current_run_id / recovery 标识
-> local_sessions.metadata 写入 task_status=pending/running
-> 运行中写 local_run_checkpoints / local_run_store
-> 失败或取消时写 task_recoverable=true / interrupted_run_id / task_error_code
-> 用户点击恢复
-> 创建新的 recovery run
-> 读取 source run 的 checkpoints/store/events
-> 构造 recovery message
-> 用同一个 session_id 和 sandbox work_dir 继续执行
```

## 和 LambChat 一样的点

- 恢复时会创建一个新的 run，并通过 `resumed_from_run_id` 指向失败 run。
- session metadata 会维护 `current_run_id`、`task_status`、`task_recoverable`、`interrupted_run_id`。
- 失败 run 的 checkpoint/store/event 会被注入恢复上下文，而不是只重发用户原始消息。
- SearchAgent 使用同一个 `session_id`，远程 sandbox 按用户复用，所以 Daytona/E2B `work_dir` 中已生成的文件可以继续利用。
- 前端会看到 `recovering` / `resumed_from_run_id` 事件，不再只是普通新任务。
- 增加了单实例 recovery lock，避免重复点击导致多个恢复 run。

## 和 LambChat 仍不同的点

- LambChat 的完整 DeepAgents 路径依赖 LangGraph checkpointer，恢复时由 DeepAgent 从同一个 `thread_id=session_id` 的 checkpoint 中恢复 message/state。
- LocalAgent 的轻量 httpx runtime 没有 LangGraph 节点级状态机，所以它不能做到“从某个 graph node 精确继续执行”。
- LocalAgent 的轻量恢复是 checkpoint-informed recovery：读取失败前的 lightweight checkpoint/store/event，然后让新 run 继续，而不是裸重跑。
- 如果 `LOCAL_SEARCH_AGENT_RUNTIME=deepagents` 且依赖/配置完整，DeepAgents 路径会更接近 LambChat 原生恢复能力。

## 面试讲法

可以这样讲：

```text
恢复任务不是复用旧 run，而是创建一个 recovery run，并通过 resumed_from_run_id 关联旧 run。关键不是 run id 是否新建，而是新 run 是否能拿到旧 run 的状态。LocalAgent 现在在失败时把 interrupted_run_id、task_recoverable、task_error_code 写进 session metadata，同时把运行状态写入 Mongo checkpoint/store。恢复时读取这些 checkpoint、store 和工具事件，构造 recovery context 注入模型，并继续复用同一个 session_id 和 sandbox work_dir。这样行为上接近 LambChat：新 run 承载恢复执行，旧 run 提供 checkpoint 和上下文。
```

