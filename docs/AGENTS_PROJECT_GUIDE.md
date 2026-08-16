# LocalAgent 项目要点

LocalAgent 当前收敛为三类 Agent，尽量对齐 LambChat 的 Agent 架构：

- `fast`：快速响应型 Agent，不默认使用 sandbox，适合普通问答和轻量任务。
- `search`：主力工程化 Agent，默认走 `DeepAgents + LangGraph + MongoDB checkpoint/store + sandbox + tool timeline + artifact reveal`。
- `team`：多角色协作入口，保留团队规划和多 Agent 扩展方向。

建议优先阅读：

- [LAMBCHAT_ALIGNMENT_CURRENT.md](./LAMBCHAT_ALIGNMENT_CURRENT.md)：当前和 LambChat 对齐后的主链路、数据流、恢复、sandbox、MCP/Skills、前端事件流。
- [RECOVERY_LAMBCHAT_ALIGNMENT.md](./RECOVERY_LAMBCHAT_ALIGNMENT.md)：恢复任务和 checkpoint 的详细说明。
- [REMOTE_SANDBOX_WORK_DIR.md](./REMOTE_SANDBOX_WORK_DIR.md)：Daytona/E2B 远程 sandbox 的 work_dir 设计。
- [SANDBOX_LAMBCHAT_ALIGNMENT.md](./SANDBOX_LAMBCHAT_ALIGNMENT.md)：sandbox 能力对齐说明。
- [LAMBCHAT_DEMO_GAP_ANALYSIS.md](./LAMBCHAT_DEMO_GAP_ANALYSIS.md)：和 LambChat 演示效果的差距分析。

面试时可以这样概括：

```text
这个项目不是只做了一个聊天壳，而是把 Agent 运行过程工程化：TaskManager 管 run/status/cancel/resume，Presenter + SSE 把模型输出、工具调用、sandbox 状态、todo、artifact reveal 全部事件化；SearchAgent 走 DeepAgents/LangGraph，MongoDB 做 checkpoint/store，Redis 预留缓存和分布式队列能力，sandbox 用 Daytona/E2B work_dir 隔离文件和命令执行，MCP/Skills 则分别作为工具扩展和 prompt 能力注入。
```

