# Team Agent 的上下文与 Checkpoint

## 结论

Team Agent 的子代理 checkpoint 是**逻辑隔离的**，但不是每个子代理创建一个独立的 MongoDB checkpointer。

```text
同一个 MongoDB checkpoint backend
└── thread_id = session_id
    ├── 主 Team Router 的 checkpoint namespace
    ├── planner 子代理的 namespace
    ├── designer 子代理的 namespace
    └── executor 子代理的 namespace
```

因此：

- 子代理不会直接共享主 Agent 的完整消息历史。
- 子代理之间不会自动共享彼此的完整消息历史。
- 它们可以共享同一个 session 的 Store、sandbox 和外部工具资源。
- Router 通过 `task` 工具把具体子任务描述传给成员，并接收成员的摘要结果。
- 所有状态最终仍可以使用同一个 session 的 MongoDB checkpoint backend 恢复。

## LocalAgent 的运行过程

1. `team_router_node` 根据 `team_id` 读取持久化 Team 配置。
2. 用 `get_async_checkpointer(thread_id=session_id)` 获取当前 session 的 checkpoint backend。
3. 使用 `create_deep_agent(..., checkpointer=inner_checkpointer, subagents=custom_subagents)` 创建 Router 图。
4. 每个 Team member 被编译成一个 DeepAgents `SubAgent`，并通过 `task` 工具按需调用。
5. DeepAgents 准备子代理状态时会排除父图的部分运行状态，并把子代理的 `messages` 替换成当前任务描述。
6. LangGraph 为嵌套子图生成 checkpoint namespace；事件处理器从 `checkpoint_ns` 判断当前是哪个角色并展示角色名和头像。
7. 子代理返回结果后，DeepAgents 将结果包装成父 Router 可消费的 `ToolMessage`，Router 再综合结果。

## 为什么上下文是独立的

如果每个成员都拿到完整的 Team 对话，会产生两个问题：

- 视觉角色会看到大量与视觉无关的规划和工具日志。
- 角色之间的中间推理会互相污染，导致重复执行或错误复用决策。

DeepAgents 的 `task` 调用默认只给成员一条明确的任务描述，同时保留必要的运行配置。成员完成后只把结果摘要返回给 Router，这就是“共享任务目标，不共享完整思维轨迹”。

## 不是完全物理隔离

checkpoint namespace 隔离不代表资源隔离：

- 同一个 session 的 Store 可能被多个成员访问。
- 同一个 sandbox/work_dir 可能被多个成员访问。
- MCP、文件和数据库工具可能指向同一个用户资源。
- Router 收到成员结果后可以再次派发任务，成员也可能修改共享文件。

因此 Team 的协作边界是：**上下文独立，交付资源可共享，结果通过 Router 汇总**。如果需要更强隔离，应为成员分配独立 sandbox/work_dir，并限制各角色的工具权限。

## 恢复时发生什么

恢复一个 Team session 时，系统按同一个 `session_id/thread_id` 读取 checkpoint。主 Router 和已经创建过的子图 namespace 可以被 LangGraph 重新定位；`run_id` 用于定位本次运行的事件、错误和恢复来源，不是替代 `thread_id` 的长期会话键。

如果一个子代理任务已经产生结果，恢复时不应再次盲目执行；应根据 checkpoint 中的任务调用、ToolMessage 和当前节点判断是否继续。当前 LocalAgent 的外层 Team graph 仍是无状态包装层，真正的对话与 DeepAgent 执行状态由内层 checkpointer 保存。
