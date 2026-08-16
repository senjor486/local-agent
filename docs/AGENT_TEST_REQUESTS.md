# LocalAgent Agent 功能测试请求集

本文档提供一组可以直接复制到 LocalAgent 前端的测试请求，用于验证 Agent 的推理、工具调用、计划、流式事件、checkpoint、sandbox、MCP、Skills、图片输入、Team 协作和失败恢复能力。

建议使用 Docker 启动项目后访问：

```text
http://localhost:8001
```

测试前确认：

- MongoDB、Redis 和 `localagent` 容器正常运行。
- `search` Agent 已启用远程 sandbox。
- 需要 MCP 的用例已经在设置页启用对应 MCP。
- 需要图片生成的用例已经配置图片生成 API。
- 测试时记录 `session_id`、`run_id` 和前端事件时间线。

## 1. 快速问答与模型调用

### 请求

```text
请用中文解释什么是 LangGraph checkpoint，并用一个简单的 Python 例子说明它如何保存和恢复状态。
```

### 建议 Agent

`fast`

### 预期结果

- 出现 `task:status` 和流式 `message:chunk`。
- 不需要启动远程 sandbox。
- 最终返回中文答案。
- 只发生少量模型调用，不应出现大量工具循环。

### 验收重点

- 用户配置的模型、Base URL 和 API Key 是否真正生效。
- 流式文字是否实时显示，而不是切换会话后才出现。
- 运行结束后状态是否为 `completed`。

## 2. Search Agent 计划与文件检索

### 请求

```text
请先检查当前 sandbox 工作区中有哪些项目，然后查找所有 HTML、CSS 和 JavaScript 文件。给出项目结构摘要，并说明你实际读取了哪些文件。
```

### 建议 Agent

`search`

### 预期工具

```text
task:status
sandbox:starting
sandbox:ready
todo:updated
sandbox_list_files
sandbox_search_files
sandbox_read_file
```

### 验收重点

- 前端展示一个总计划表。
- 后续的小工具事件不会覆盖总计划表。
- 工具时间线中能看到真实工具名、参数和结果。
- Agent 不应只返回 `/home/daytona/...` 路径而不说明读取结果。

## 3. Sandbox 文件创建与 reveal_project

### 请求

```text
请在当前 sandbox 中创建一个名为 healthy-diet-demo 的静态网页项目，包含 index.html、styles.css 和 script.js。页面主题是“健康饮食一周计划”，使用中文，包含响应式布局、食谱卡片和简单的筛选交互。完成后请通过项目预览方式交付，不要只返回 sandbox 路径。
```

### 建议 Agent

`search`

### 预期工具

```text
sandbox_mkdir
sandbox_write_file
sandbox_read_file
reveal_project
```

### 验收重点

- 项目文件确实创建在 sandbox 的 `work_dir` 中。
- `reveal_project` 成功。
- 前端出现可点击的项目预览入口。
- 不应只展示 `/home/daytona/healthy-diet-demo/index.html`。
- 运行状态只有在 reveal 成功后才能变成 `completed`。

## 4. 图片生成和资产交付

### 请求

```text
请在 sandbox 中创建一个英文的复古电影主题网页，包含 Hero 区、三张内容卡片和响应式布局。请生成至少三张真实 PNG 图片作为页面素材，并把图片放入项目 assets 目录，最后通过 reveal_project 交付可预览页面。不要使用 SVG、CSS 渐变或纯色占位图代替真实图片。
```

### 建议 Agent

`search`

### 预期工具

```text
image_generate
upload_url_to_sandbox
sandbox_write_file
reveal_project
```

### 验收重点

- `image_generate` 返回成功结果。
- 图片被传入 sandbox，而不是只保留一个宿主机 URL。
- HTML 使用相对路径，例如 `assets/hero.png`。
- `reveal_project` 的文件清单中包含 PNG/JPG/WebP。
- 图片传输失败时应出现 `tool:error`，不能继续声称页面已完成。

## 5. 测试图片输入

### 请求

先在对话框粘贴一张图片，然后发送：

```text
请分析我刚才上传的图片，描述它的布局、主色、字体层级、卡片结构和视觉风格。然后基于这些特点提出一个可复用的网页设计方案。请先分析图片，再给方案，不要要求我重新上传图片。
```

### 建议 Agent

`search`

### 预期结果

- 请求上下文中包含图片附件。
- 模型能够在同一次请求中处理图片和文字要求。
- 不应只回答“请重新上传图片”。
- 事件中应能看到附件相关的输入信息。

### 失败判定

- 只发送了文字，没有图片附件。
- Agent 忽略图片，直接生成通用方案。
- 多轮工具调用后图片上下文丢失。

## 6. MCP 工具发现与调用

### 前置条件

在设置页导入并启用一个可用的 MCP，例如搜索、地图或天气 MCP。

### 请求

```text
请使用当前已启用的 MCP 工具查询广州今天的天气，并说明你调用了哪个 MCP server 和哪个具体工具。不要凭记忆回答。
```

### 预期工具链

```text
search_tools
具体 MCP 工具
tool:result
最终回答
```

### 验收重点

- MCP 页面显示 server 为 enabled。
- 工具数量大于 0，或首次调用时能完成 lazy load。
- 事件中出现 `source: "mcp"`。
- 最终答案包含工具返回的实际数据。
- Agent 不应在未调用工具时声称“当前没有搜索工具”。

### 失败排查

检查：

- MCP 配置中的 `command`、`args`、`env` 是否正确。
- stdio MCP 的命令是否能在 sandbox 中执行。
- streamable HTTP MCP 的 URL 是否能从当前运行环境访问。
- `search_tools` 是否真的发现并加载了目标工具。

## 7. Skill 注入与使用

### 前置条件

导入一个包含 `SKILL.md` 的 Skill，并在设置页启用它。Skill 内容应包含一个容易验证的规则，例如：

```text
生成网页时必须包含一个 accessibility 检查清单。
```

### 请求

```text
请创建一个关于城市骑行的响应式网页。按照当前启用的 Skill 执行，并在最终交付中列出 Skill 规定的 accessibility 检查结果。
```

### 建议 Agent

`search`

### 预期结果

- Skill 被读取并组织到 system prompt 或 runtime context。
- 生成结果体现 Skill 中的具体规则。
- Skill 不应只显示在设置页而没有进入 Agent 上下文。
- Skill 禁用后重复测试，结果应不再强制包含该规则。

## 8. Checkpoint 多轮连续任务

### 第一轮请求

```text
请在 sandbox 中创建一个名为 checkpoint-demo 的项目，先创建 index.html，并在页面中写一个标题“第一阶段”。
```

等待第一轮完成后，在同一个会话发送：

```text
继续刚才的 checkpoint-demo 项目，不要重新创建项目。请读取现有 index.html，把标题改成“第二阶段”，并新增 styles.css，最后通过 reveal_project 交付。
```

### 验收重点

- 第二轮使用相同 `session_id`，但会产生新的 `run_id`。
- Agent 能读取第一轮创建的文件。
- LangGraph 从 MongoDB checkpoint 恢复上下文。
- 第二轮不会把任务当成全新项目。
- 同一个 session 的 sandbox/work_dir 被复用。

## 9. 失败任务恢复

### 第一轮请求

```text
请创建一个包含 index.html、styles.css 和 assets/hero.png 的网页项目，并在所有文件完成后交付预览。
```

在运行中途手动取消，或临时让图片上传失败。

### 第二轮请求

点击恢复，或发送：

```text
请从上一次失败的位置继续，不要重新开始。先检查已经存在的文件和图片，再补齐缺失资源，最后重新执行 reveal_project。
```

### 预期结果

- 生成新的 `run_id`。
- 保留 `resumed_from_run_id`。
- 沿用原 `session_id` 和 checkpoint。
- Agent 先检查已有文件，而不是无条件重建。
- 已完成的文件不会被重复覆盖。

### 验收重点

- 恢复不是简单复制原始用户消息重新执行。
- checkpoint 能提供上一轮的消息、工具结果和任务状态。
- 外部副作用仍需要工具幂等设计。

## 10. Team Agent 真实协作

### 请求

```text
请为“批量生成 4 张健康食品电商组图”创建并使用一个团队。至少拆分为：需求策划、视觉设计、图片执行、质量检查四个角色。先生成总计划，再使用 task 将任务分配给成员，成员完成后汇总结果。不要由 Router 单独生成全部图片。
```

### 建议 Agent

`team`

### 预期事件

```text
todo:updated
create_agent_team
task
subagent:start
subagent:event
handoff
image_generate
reveal_project 或 reveal_file
```

### 验收重点

- Router 先生成总计划。
- 出现真实的 `task` 调用。
- 至少有两个不同成员执行任务。
- 成员有自己的角色 prompt 和 handoff 结果。
- Router 最后汇总，而不是直接跳过协作。

如果只看到一次 `image_generate`，没有 `task`、`subagent` 或成员事件，说明 Team 没有真正发生多 Agent 协作。

## 11. 用户记忆与 session 隔离

### 第一会话请求

```text
记住：我偏好使用中文回答，代码示例优先使用 Python，并且网页项目默认需要移动端适配。
```

### 第二会话请求

```text
请创建一个简单的网页项目。根据我的稳定偏好决定语言、代码示例和响应式策略，并说明哪些偏好被使用了。
```

### 验收重点

- 用户级稳定偏好可以跨 session 使用。
- 一次性任务细节不应自动污染另一个 session。
- 当前 session 的 checkpoint 内容只在当前会话连续任务中恢复。
- 记忆注入应保持精简，不能把所有历史会话全文塞入 prompt。

## 12. 工具失败与错误边界

### 请求

```text
请使用 upload_url_to_sandbox 把 http://localhost:9999/not-found.png 下载到当前 sandbox 的 assets/not-found.png。如果失败，请停止继续编辑，并返回实际错误类型、失败原因和建议的下一步。
```

### 预期结果

- 出现 `tool:error`。
- 错误中包含 HTTP、连接或下载失败信息。
- Agent 不应把失败工具调用标记为成功。
- 不应继续重复调用同一个失败工具超过合理次数。
- 运行状态应为 `failed` 或 `recoverable`，而不是 `completed`。

这个用例专门验证：

- `success:false` 语义识别；
- `SemanticToolResultMiddleware`；
- Presenter 的错误事件；
- TaskManager 的完成门禁；
- 失败任务的恢复能力。

## 13. 历史会话和事件回放

### 请求

```text
请执行一个需要多步工具调用的任务：读取当前项目结构，创建一个文本报告，保存到 sandbox，并通过 reveal_file 交付。
```

完成后：

1. 切换到另一个历史会话；
2. 再切回这个会话；
3. 刷新页面；
4. 打开运行事件或工具时间线。

### 验收重点

- 用户消息、Agent 回复和附件不会串到其他 session。
- 工具事件顺序保持稳定。
- 历史会话不会因为一次性加载过大的 trace 而卡死。
- 前端可以从 MongoDB/Redis 回放已完成事件。

## 14. 测试记录模板

每次测试建议记录：

```text
测试名称：
日期：
Agent：
session_id：
run_id：
是否启用 sandbox：
是否使用 MCP：
是否使用 Skill：
是否产生计划：
是否产生 tool:start/tool:result：
是否产生 tool:error：
是否成功 reveal：
最终状态：
问题现象：
MongoDB / Docker 日志：
```

## 15. 推荐执行顺序

建议按以下顺序测试：

1. Fast 基础问答，确认模型调用和流式输出。
2. Search 文件检索，确认 sandbox、计划和工具时间线。
3. 网页创建与 `reveal_project`，确认文件交付。
4. 图片生成与图片输入，确认二进制资源链路。
5. MCP lazy load，确认工具发现和实际调用。
6. Skill 注入，确认 Skill 进入上下文。
7. Checkpoint 多轮任务，确认 session 连续性。
8. 取消、恢复和工具失败，确认任务生命周期。
9. Team 协作，确认 Router、task 和成员 Agent。
10. 历史会话回放，确认事件、消息和附件隔离。

这套测试的核心不是只看最终答案，而是同时检查：

```text
输入
-> session/run
-> plan
-> tool loading
-> tool call
-> checkpoint/store
-> sandbox/MCP/Skill
-> Presenter event
-> SSE
-> artifact reveal
-> terminal status
```

