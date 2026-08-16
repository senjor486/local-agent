# LambChat 演示效果差距分析

截图里的效果不是单一“聊天页面”，而是一组 Agent 工程能力叠加出来的：

```text
用户目标
-> Agent 制定 todo/checklist
-> 按需读取 Skill
-> 创建 sandbox 工作目录
-> 执行命令/调用工具
-> 并行生成图片或产物
-> 预览/校验结果
-> 流式输出解释和执行轨迹
```

## 当前已补齐

- **真实流式输出**：本地 httpx runtime 已从 `stream=false` 改为 OpenAI-compatible `stream=true`，后端逐个消费 SSE chunk 并通过 `message:chunk` 推给前端。
- **流式 tool_call 聚合**：模型在流式响应里返回 `delta.tool_calls` 时，后端会聚合工具名和 arguments，流结束后执行工具，再继续下一轮流式回答。
- **SSE 前端渲染**：前端原本已支持 `message:chunk`，现在接收到的是真实模型 token 流，不再是后端按空格拆分的假流式。
- **inline activity 基础版**：工具、MCP、sandbox 事件会插入聊天流，显示为类似 LambChat 的绿色执行胶囊。
- **Sandbox 基础执行**：SearchAgent 已有 `sandbox_mkdir`、`sandbox_execute`、`sandbox_read_file`、`sandbox_write_file`、`sandbox_list_files`、`sandbox_search_files`。
- **Skill progressive disclosure 基础版**：Skills 通过 `/skills/{name}/SKILL.md` 暴露，模型可用 `list_skills` / `read_skill_file` 读取。
- **MCP 调用链路**：已支持用户设置中的 MCP lazy load，并将 MCP 工具转换为 OpenAI-compatible tools。

## 仍然缺的能力

- **Todo/checklist 可视化**：截图里 `4/4 已完成` 是任务计划状态组件。当前 LocalAgent 还没有独立的 todo tool 和 checklist 状态模型，只能通过普通文本或 tool events 表达。
- **artifact/project preview 基础版**：SearchAgent 可以调用 `reveal_project` 把 sandbox 项目目录登记为 artifact，并通过 `/api/artifacts/{id}/preview/` 预览 `index.html`。当前还缺截图校验、版本化 diff、下载打包和完整文件树面板。
- **图片生成工具链**：截图里调用 `opencli oaifree-hub image ...`。LocalAgent 目前没有接入稳定的 image generation tool，也没有把生成图片作为 artifact 展示。
- **并行工具执行调度**：截图里“generate images in parallel”依赖 Agent runtime 对多个工具/子任务并发调度。当前本地 httpx runtime 是逐个 tool_call 执行，DeepAgents 路径才更适合扩展并行。
- **命令输出流式回传**：当前 `sandbox_execute` 是命令结束后一次性返回 stdout/stderr；LambChat 的 E2B backend 支持 stdout/stderr callback，更接近实时终端流。
- **完整远程 sandbox 隔离**：当前默认是本地文件系统边界，不是 Daytona/E2B 容器级隔离。
- **更完整的 Skill 文件系统**：当前 Skill 文件存 MongoDB 并通过 `read_skill_file` 模拟 `/skills/`，还不是 DeepAgents backend 里的完整虚拟文件系统。

## 下一步建议

优先级建议如下：

1. **Todo tool**：新增 `todo_create`、`todo_update`、`todo_complete`，并在前端渲染 checklist card。
2. **Artifact model 增强**：当前已有 `local_artifacts`，后续补 artifact 版本、缩略图、下载包和删除清理。
3. **Preview UI 增强**：当前是“打开预览”链接，后续做内嵌 iframe 预览面板、文件树和移动端预览。
4. **Command streaming**：将 `sandbox_execute` 升级为异步进程，stdout/stderr 分块发 `tool:delta`。
5. **Image tool**：接入一个明确的图片生成 API，并把结果写入 sandbox/artifacts。
6. **DeepAgents path**：把 SearchAgent 切到 `LOCAL_SEARCH_AGENT_RUNTIME=deepagents` 后，对接 Daytona/E2B 真实 sandbox。

面试讲法：

```text
截图里的体验本质上是 Agent Runtime 的可观测执行轨迹。它不是简单把回答流式输出，而是把计划、Skill 读取、工具调用、sandbox 命令、产物生成、校验结果都事件化，再由前端投影成 checklist、tool pills 和 artifact preview。LocalAgent 当前已经补齐真实 token streaming、tool_call 聚合、SSE、inline activity、本地 sandbox 工具和 reveal_project 项目预览基础链路；下一步重点是 todo 状态模型、预览 UI 增强和命令 stdout/stderr 的实时流。
```
