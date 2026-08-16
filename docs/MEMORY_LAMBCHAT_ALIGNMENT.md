# LocalAgent 用户记忆说明

本文说明 LocalAgent 当前的用户记忆实现、与 LambChat 的对齐结果，以及仍然保留的工程差异。

## 1. 当前实现

LocalAgent 使用 MongoDB 的 `native_memories` 集合保存用户级长期记忆。记忆通过 `user_id` 隔离，因此同一个用户可以跨会话复用稳定信息；不同用户之间不会互相读取。

当前支持四类记忆：

- `user`：用户身份、偏好和工作方式。
- `feedback`：用户明确要求保持或避免的行为。
- `project`：长期项目目标、约束和背景。
- `reference`：外部文档、系统或 URL 等参考信息。

一次请求中的记忆流程如下：

1. `MemoryIndexMiddleware` 为当前 `user_id` 构建轻量 `<memory_index>`，只注入标题和短标签。
2. Agent 需要历史细节时调用 `memory_recall`，而不是把所有记忆全文放进上下文。
3. 用户也可以通过 `memory_retain` 和 `memory_delete` 手动管理记忆。
4. 请求完成后，后台任务从用户输入中判断是否存在值得长期保存的信息，并自动去重或更新已有记忆。
5. 记忆达到阈值后由 compaction agent 按类型合并、去重，并清理低访问率的过期自动记忆。

## 2. 已与 LambChat 对齐的部分

- MongoDB native memory 数据模型和 `user_id` 隔离方式。
- `memory_retain`、`memory_recall`、`memory_delete` 工具接口。
- `user`、`feedback`、`project`、`reference` 四类记忆。
- 标题、摘要、标签、正文、来源、访问次数和时间戳等字段。
- MongoDB 元数据与 LangGraph Store 长正文分离保存。
- 文本检索、可选 embedding 混合检索和可选 rerank。
- Memory Index 的轻量注入模式，以及“先看到索引、需要时再 recall”的策略。
- 自动保留、LLM 分类、去重更新、Redis 分布式锁和跨实例缓存失效通知。
- 自动压缩策略：按类型分组、批量合并、保护 manual 记忆、清理长期未访问的自动记忆。
- 每个用户 40 条自动记忆触发压缩，用户总记忆上限 200 条。
- 记忆 Pub/Sub 在运行时启动，并在应用关闭时释放监听器。
- 记忆模块使用与聊天一致的模型配置解析：`NATIVE_MEMORY_MODEL` 可填写模型配置 ID，也兼容旧模型字符串。

## 3. 本次补齐的差异

本次没有复制覆盖 LambChat 文件，只做了三处行为对齐：

1. 在 `src/infra/llm/models_service.py` 增加 `resolve_model_reference`，让记忆任务能够按设置页中的模型 ID 找到正确的模型配置。
2. 修改 native backend 的记忆模型创建逻辑，改为调用统一解析链；用户设置的供应商、API 地址、密钥和模型参数能够生效。
3. 恢复索引短标签长度为 25 个字符，并补充 `close_memory_pubsub`，保证展示信息和服务生命周期与 LambChat 一致。

## 4. 与 LambChat 保留的差异

这些差异属于 LocalAgent 的本地工程适配，不是用户记忆语义差异：

- LocalAgent 使用自己的运行时调度器 API；LambChat 的调度器实现不同。
- LocalAgent 保留了更完整的 Memory API、诊断面板和前端管理页面。
- LocalAgent 的模型、MongoDB 和 Redis 配置由本项目的设置服务统一管理。

## 5. 尚未默认改变的设计

当前仍然采用 LambChat 的用户级 Memory 语义：自动注入范围是当前 `user_id` 的跨会话记忆。

“按 `user_id + session_id` 保存当前任务目标和约束，并且默认只注入当前 session”是可以继续增加的 Session Memory 增强，但它会改变现有语义，因此没有在本次对齐中偷偷启用。若实现该增强，建议把它作为独立 scope，并保留用户级记忆作为跨会话稳定偏好。

## 6. 面试表述

可以这样描述：

> 我把短期执行状态、结构化 Store 和长期用户记忆分开。Checkpoint 用于恢复一次运行，Store 用于 namespace/key 数据，Memory 用 MongoDB 保存跨会话仍有价值的用户事实。上下文只注入轻量 Memory Index，模型需要细节时再通过 recall 检索；请求结束后异步做记忆提取、去重和分类，达到阈值后按类型压缩，并通过 Redis 锁和 Pub/Sub 保证多实例下不会重复处理或读取旧索引。

