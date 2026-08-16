# 项目与会话组织

## 当前能力

LocalAgent 现在支持项目下管理多个会话：

```text
用户
├── 项目 A
│   ├── Session 1
│   └── Session 2
├── 项目 B
│   └── Session 3
└── 未分类会话
```

- 在左侧“项目”区点击 `+` 创建项目。
- 选中项目后，新建并发送的会话会带上该项目的 `project_id`。
- 会话卡片的项目按钮可将已有会话移入项目或移回未分类。
- 可按项目过滤会话。
- 删除项目时可选择删除其中会话，或只删除项目并将会话移回未分类。
- 会话卡片支持收藏和取消收藏，并可按收藏筛选。
- 项目、会话和用户均通过 `user_id` 做访问校验。

## 数据边界

项目是会话和交付物的组织维度：

```text
project: local_projects
session: local_sessions.metadata.project_id
run: local_runs.session_id
checkpoint: session_id/thread_id
memory: native_memories.user_id
```

因此项目不会改变 LangGraph checkpoint 的恢复边界，也不会在当前版本自动把 Memory 改成项目级。一个项目可有多个 session；每个 session 的短期对话、工具调用和 checkpoint 仍彼此独立。

## 与 LambChat 的对应

本实现对齐了 LambChat 的核心交互语义：创建项目、项目下新建会话、移动会话、按项目过滤、删除项目时保留或删除会话。

LocalAgent 使用 `local_projects` / `local_sessions`，因为它的本地运行时使用同步 MongoDB 适配器；LambChat 使用其完整的异步 SessionStorage 和 `projects` 集合。这是存储实现差异，不改变用户侧的项目与会话关系。

## 未在本次实现的项目能力

- 收藏项目实体化为独立项目记录。
- 项目排序、重命名和图标编辑的可视化菜单。
- 项目级文件库筛选与批量操作。
- 外部渠道自动按频道创建项目。
- 项目级长期 Memory scope。

## 启动注意

项目后端源码通过 Dockerfile 复制进镜像，Compose 没有挂载 `src` 目录。修改后端代码后需要重新构建：

```powershell
docker compose up -d --build localagent
```

前端目录是挂载的，前端文件通常刷新页面即可生效。Compose 现在会读取 `.env` 中的 `ENABLE_MEMORY`，不会再用固定值覆盖它。

最后一项需要单独设计：稳定用户偏好应该继续按 `user_id` 跨项目共享，而项目背景、长期约束和决策可改为 `user_id + project_id`，避免不同项目互相污染。
