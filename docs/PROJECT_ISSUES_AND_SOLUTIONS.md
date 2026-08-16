# LocalAgent 项目问题复盘与解决方案

这份文档记录 LocalAgent 构建过程中最适合写进简历、项目复盘和面试讲解的问题。每个问题按“现象、原因、解决、面试讲法”组织。

## 1. 模型供应商差异

现象：
- 不同模型网关的 `base_url`、`api_key`、模型名、错误类型和流式返回并不完全一致。
- 有些服务兼容 OpenAI `/chat/completions`，但在 tool calls、stream、图片生成、超时错误上存在差异。
- 用户希望在前端配置多个模型，而不是全站只读一组 `.env`。

原因：
- Agent runtime 不能绑定单一 SDK，否则切换供应商会影响整条调用链。
- LLM 调用不只是文本生成，还包括流式输出、工具调用、错误归因、重试策略和模型能力判断。

解决：
- 抽象 OpenAI-compatible 调用层，统一用 `base_url + api_key + model` 组织请求。
- 设置页支持多模型 profile，允许启用、禁用、设默认模型。
- API Key 不明文回显，只返回是否已配置。
- 保留真实异常类型，例如 `HTTPStatusError`、`ReadTimeout`、`PermissionDeniedError`，方便排障。

面试讲法：
```text
我没有把 Agent 绑定到单一模型 SDK，而是做了 OpenAI-compatible adapter。运行时优先读取用户级模型配置，并保留真实异常类型，这样能区分鉴权、超时、模型权限和响应格式问题。
```

## 2. 历史会话打开卡顿

现象：
- 点击历史会话后页面卡住，尤其是工具调用多、输出很长的 run。
- 旧会话可能一直显示 `pending/running`，导致前端误以为任务还在执行。

原因：
- 历史会话如果一次性加载全部 messages、runs、events，会阻塞浏览器主线程。
- `run_events` 里包含大量 `message:chunk`、`tool:start/result`、`sandbox:*`、`checkpoint` 事件。
- 服务重启后，进程内任务状态丢失，但 MongoDB 里可能仍残留 active run。

解决：
- 会话详情只加载最近窗口，例如最近 200 条消息和 50 个 run。
- run events 单独分页或限制 replay window。
- 前端对超大事件文本做截断，完整 JSON 放详情面板。
- 服务启动时 reconciliation，把遗留 active run 标记成可恢复失败或取消。

面试讲法：
```text
历史 trace 不能一次性全量渲染。我把会话、run、events 分层加载，并在服务启动时修正遗留 active run，避免页面被大 trace 阻塞或永远卡在 pending。
```

## 3. 图片输入无法自动处理

现象：
- 上传图片后，单步识别能成功，但复杂任务里 Agent 有时要求重新上传。
- 用户说“参考刚才那张图”时，Agent 可能拿不到图片上下文。

原因：
- 图片不是普通文本，必须作为 attachment 绑定到 message/run/session。
- 如果后续请求没有携带 attachments，模型只能看到文字引用。
- 恢复任务时如果 recovery context 不带附件，也会造成图片断链。

解决：
- 上传图片后保存 file record，并把 attachment 写入 message。
- 前端发送消息时同时提交文本和 attachments。
- 后端在用户提到“图片、参考图、image、photo”等关键词但本轮无附件时，回填当前 session 最近图片附件。
- 恢复任务时保留相关附件上下文。

面试讲法：
```text
多模态 Agent 的关键不是上传接口，而是 attachment 生命周期。图片要从 upload、message、run、session 到 recovery context 一路可追踪。
```

## 4. 生成文件后无法查看

现象：
- Agent 在 sandbox 里生成网页、图片或项目，但只返回 `/home/daytona/...` 这种内部路径。
- 用户无法在本机直接访问远程 sandbox 文件。

原因：
- sandbox 路径是隔离环境内部路径，不等于宿主机路径。
- 文件生成只是执行完成，不等于完成用户交付。
- 缺少 reveal 步骤时，前端无法把产物转换成可点击资源。

解决：
- 增加 `reveal_file` 和 `reveal_project`，把 sandbox 文件发布成前端可访问 artifact。
- prompt 里要求生成文件、图片、网页、项目后必须调用 reveal 工具。
- 前端展示预览卡片，而不是只展示内部路径。

面试讲法：
```text
sandbox 文件路径不是交付物。Agent 生成文件后必须经过 reveal_file 或 reveal_project，把隔离环境里的文件发布成可访问 artifact。
```

## 5. `reveal_file` 没有正常暴露文件

现象：
- Agent 已经生成图片或文件，但前端只显示沙箱路径。
- `reveal_file` 返回 `/api/upload/file/...` 后，前端仍不能点击预览。
- 有些单文件结果只出现在 tool timeline，没有以卡片形式进入聊天区。

原因：
- `reveal_file` 输入有三种形态：本地路径、`http(s)` URL、上传代理 `/api/upload/file/...`。
- 早期实现把 `/api/upload/file/...` 当成本地路径，导致再次走 sandbox/backend 读取，最终失败。
- 前端原本主要处理 `reveal_project`，没有把 `reveal_file` 的单文件结果渲染成 artifact card。

解决：
- 后端优先识别 `/api/upload/file/...`，直接返回结构化文件结果，不再二次读取。
- 统一输出 `key / url / name / type / mime_type / size / _meta`。
- 前端新增单文件 artifact 卡片，图片展示缩略图，普通文件展示打开入口。
- 相对 URL 用 `window.location.origin` 归一化，兼容本地、Docker、远程部署。

面试讲法：
```text
reveal_file 的本质是把内部文件转成可访问 artifact。后端负责上传和返回结构化文件元数据，前端负责把结果渲染成可点击/可预览卡片，而不是让用户看到 sandbox 内部路径。
```

## 6. Checkpoint、Store、Events 的边界

现象：
- 容易把事件日志、checkpoint 和 store 混在一起。
- 恢复任务时，如果只看事件日志，很难真正继续执行。

原因：
- `Events` 记录发生过什么，用于审计、回放、timeline。
- `Checkpoint` 记录执行到哪里，用于恢复状态。
- `Store` 保存跨步骤或跨 run 的可复用信息。

解决：
- `local_run_events` 保存结构化事件。
- `local_run_checkpoints` 保存轻量状态快照。
- `local_run_store` 保存中间产物、final output、runtime store。
- 失败或取消时写入 `interrupted_run_id`、`task_recoverable`、`task_error_code`。

面试讲法：
```text
events 回答“发生了什么”，checkpoint 回答“能从哪里继续”，store 回答“哪些信息要跨步骤保留”。三层分开后，前端 timeline、任务恢复和长期上下文都更清晰。
```

## 7. 历史 trace 过大

现象：
- 长任务产生大量模型 chunk、工具参数、工具结果、HTML/CSS、base64 或错误堆栈。
- 打开历史 run 时页面渲染慢，工具详情撑爆页面。

原因：
- Agent trace 是高频事件流，不适合全部进入聊天区。
- 工具结果可能很大，直接渲染 JSON 会阻塞页面。

解决：
- 事件接口按最近 N 条回放，并返回 `total/truncated`。
- 前端限制单条事件渲染长度。
- 工具卡片默认只展示摘要，详情点击展开。
- 聊天区只展示主要消息、关键活动和 artifact，完整 trace 放事件面板。

面试讲法：
```text
Agent trace 不能直接当聊天记录渲染。我把用户可读输出和调试事件分层，聊天区展示结果，tool timeline 展示摘要，完整 JSON 按需展开。
```

## 8. 恢复任务像新任务

现象：
- 点击恢复后，前端看起来像启动了一个新 run。
- 用户担心没有接着失败点继续。

原因：
- 工程上恢复通常不会复用旧 run id，而是创建一个 recovery run。
- 关键不是 run id 是否变化，而是新 run 是否关联旧 run，并读取旧 run 的 checkpoint/store/events。

解决：
- 恢复时创建新 run，并写入 `resumed_from_run_id` 和 `recovery_reason`。
- session metadata 维护 `interrupted_run_id`、`task_recoverable`、`task_error_code`。
- 恢复前读取旧 run 的 checkpoint、store 和最近 events，构造 recovery context。
- SearchAgent 复用同一 session 和 sandbox work_dir，保留旧文件和中间产物。

面试讲法：
```text
恢复任务看起来是新 run，这是正常设计。旧 run 是失败现场，新 run 是恢复载体，两者通过 resumed_from_run_id 关联，并读取旧 run 的 checkpoint/store/events。
```

## 9. MCP 搜索工具不触发

现象：
- 添加 Tavily、百度搜索等 MCP 后，Agent 仍说没有搜索工具。
- 设置页能看到 MCP 配置，但 tool timeline 没有 `mcp__server__tool`。

原因：
- MCP 配置成功不等于 server 成功加载，也不等于模型一定会调用工具。
- MCP 有 `stdio`、`sse`、`streamable_http` 等 transport，stdio 往往依赖 sandbox 里的 `uvx/npx` 和网络。
- 保存后只显示 `env_keys` 是安全设计，不代表 API Key 丢失。

解决：
- 支持 LambChat/Claude Desktop 风格 `mcpServers` JSON。
- `url` 配置按 streamable HTTP 处理，`command + args + env` 按 sandbox/stdio 路径处理。
- Runtime 面板展示 loaded servers、tool count、load errors。
- Tool timeline 用 `mcp__server__tool` 和 `source: "mcp"` 判断是否真实调用。

面试讲法：
```text
MCP 排障要分四层：配置是否保存、server 是否加载、工具是否发现、模型是否触发。LocalAgent 在 runtime 面板和 tool timeline 里分别暴露这些状态。
```

## 总结

这些问题体现了通用 LLM Agent 的工程重点：多模型适配、历史 trace 分层、附件生命周期、sandbox 产物交付、checkpoint/store/events 分层、recovery run 语义，以及 MCP 工具加载与触发链路。

## 10. reveal_project 项目预览相对路径失效

现象：
- Agent 生成了一个前端项目，并通过 `reveal_project` 返回了 `index.html` 的访问地址。
- 直接打开 `index.html` 时，HTML 能返回 200，但页面没有样式、没有图片、没有脚本交互。
- 浏览器请求 `styles.css`、`script.js`、`assets/*.png` 等相对资源时返回 404。

原因：
- sandbox 里的项目原本是一个目录树，例如 `/home/daytona/site/index.html`、`/home/daytona/site/styles.css`、`/home/daytona/site/assets/a.png`。
- `reveal_project` 上传后，每个文件会变成独立的 `/api/upload/file/...` URL，并且文件名通常带时间戳或上传 key。
- 浏览器直接打开某个上传后的 `index.html` 时，会按这个 HTML URL 所在目录解析相对路径；但上传后的资源不再保持原始项目目录结构，所以 `./styles.css`、`assets/a.png` 会找不到。

LambChat 的做法：
- `reveal_project` 返回的不只是一个入口 URL，而是一个项目 manifest，里面包含 `files`、`entry`、`template`、`mode` 等结构化信息。
- 前端不会只依赖原始 `index.html` URL，而是读取 manifest，把项目文件恢复成一个虚拟文件树。
- 对前端项目，LambChat 通过 ProjectPreview/Sandpack 类似的预览容器加载这些文件，因此相对路径在虚拟项目环境里解析，而不是在单个上传 URL 下解析。
- `reveal_file` 侧还会处理 Markdown/HTML/SVG/CSS 等单文件里的本地引用，把可识别的本地资源一起上传并替换成可访问 URL。

LocalAgent 的解决：
- 后端 `reveal_project` 增加了文本资源重写兜底：对 HTML/CSS/JS 中的 `src`、`href`、`@import`、`url(...)` 做相对路径解析，如果目标文件存在于 manifest，就替换为对应上传 URL，并重新上传重写后的文本文件。
- 前端项目卡片改为 manifest 驱动预览：点击“预览项目”时，前端读取 `files` manifest，拉取 HTML/CSS/JS 文本，构建 blob URL，再把入口 HTML 放入 iframe 预览。
- 项目卡片保留“打开入口文件”作为原始文件入口，但正常预览优先走 manifest 组装出来的项目预览层。
- 完成校验也做了兼容：`tool:result` 既识别 `data.name/content`，也识别 `data.tool/result/output`，避免 `reveal_project` 已成功但任务被误判失败。

面试讲法：
```text
生成文件和交付文件是两件事。Agent 在 sandbox 里生成的是内部目录，用户需要的是可访问 artifact。对于多文件网页，不能只暴露 index.html，因为相对路径会在上传 URL 下失效。我参考 LambChat，把 reveal_project 设计成 manifest 驱动：后端返回完整文件清单，前端按清单恢复虚拟项目树并预览；同时后端做 URL rewrite 兜底，保证直接打开入口文件时也尽量可用。
```

仍未完全对齐的部分：
- LambChat 的项目预览更接近完整 IDE/Sandpack，支持文件树、代码查看、框架模板和更丰富的运行态。
- LocalAgent 当前是轻量 iframe 预览，已经解决静态 HTML/CSS/JS/图片的主要路径问题，但还不是完整在线编辑器。
- 后续可以增加文件树面板、入口文件切换、预览运行日志、前端构建型项目的 install/build/runtime 适配。
