# Sandbox 与 LambChat 对齐说明

本文档说明 LocalAgent 这版 sandbox 和 LambChat 的对齐点、运行边界、参数含义，以及面试时应该怎么讲。

## 1. LambChat 的 sandbox 做了什么

LambChat 的 SearchAgent 在开启 `ENABLE_SANDBOX` 后，不只是多一个文件目录，而是会为用户/会话创建一个 sandbox backend。这个 backend 可以来自 Daytona 或 E2B，并被 DeepAgents/LangGraph runtime 使用。

核心链路是：

```text
SearchAgent
-> SearchAgentContext 装配基础工具、MCP、Skills、env var、sandbox_mcp 工具
-> nodes.py 创建 sandbox backend
-> LangGraph / DeepAgents 使用 backend 读写文件、执行命令、运行子 agent
-> Presenter 发出 sandbox:starting / sandbox:ready / sandbox:error
-> SSE 前端展示 sandbox 状态和工具事件
```

LambChat 里 sandbox MCP 和普通 HTTP MCP 是分开的：

- 普通 MCP：`sse` / `streamable_http`，作为模型可直接调用的 MCP tools。
- sandbox MCP：`sandbox` transport，通过 sandbox 内的 `mcporter` 管理，模型通常用 `execute(command="mcporter ...")` 去发现和调用。

## 2. LocalAgent 现在实现了什么

LocalAgent 当前保留两条路径：

- 本地 SearchAgent sandbox：`workspace/sandboxes/{user_id}/{session_id}`，用于安全文件边界和受控命令执行。
- DeepAgents sandbox 路径：保留 LambChat 搬来的 `src/infra/sandbox`、`src/infra/backend`、`sandbox_mcp_*` 骨架，后续设置 `LOCAL_SEARCH_AGENT_RUNTIME=deepagents` 且提供 Daytona/E2B 依赖和凭证后可继续接入真实远程 sandbox。

本地 SearchAgent 已暴露这些 sandbox tools：

- `sandbox_status`：查看 sandbox id、work_dir、隔离级别。
- `sandbox_list_files`：列出 sandbox 内文件。
- `sandbox_read_file`：读取 sandbox 内文本文件。
- `sandbox_write_file`：写入 sandbox 内文本文件。
- `sandbox_mkdir`：在 sandbox 内创建目录，支持自动创建父目录。
- `sandbox_search_files`：搜索 sandbox 内文本文件。
- `sandbox_execute`：在 sandbox 内执行受控白名单命令。

## 3. sandbox_execute 的安全边界

`sandbox_execute` 不是任意 shell。它做了这些限制：

- `cwd` 必须解析在当前 sandbox 根目录内，禁止逃逸到项目或宿主机其他目录。
- 命令使用 `shlex.split` 解析，并通过 `subprocess.run(..., shell=False)` 执行，不走 shell 字符串拼接。
- 只允许 `LOCAL_SANDBOX_ALLOWED_COMMANDS` 中的命令。
- 执行时间受 `LOCAL_SANDBOX_COMMAND_TIMEOUT_SECONDS` 限制。
- 输出受 `LOCAL_SANDBOX_COMMAND_MAX_OUTPUT_CHARS` 截断。
- 每次工具调用都会进入 `tool:start` / `tool:result` / `tool:error` 事件流，前端 Tool Timeline 可观察。

这意味着现在可以让模型执行类似：

```text
sandbox_mkdir(path="reports")
sandbox_execute(command="mkdir logs")
sandbox_execute(command="python script.py", cwd="reports")
```

但不能让模型随意执行危险命令，例如不在白名单里的 `rm`、`powershell`、`curl` 等。

## 4. 新增参数

这些参数已经加入 `Settings`、`.env.example` 和 `docker-compose.yml`：

- `LOCAL_SEARCH_SANDBOX_ENABLED=true`：本地 SearchAgent 是否创建本地 sandbox 工作目录。
- `LOCAL_SANDBOX_COMMAND_ENABLED=true`：是否允许 `sandbox_execute`。
- `LOCAL_SANDBOX_COMMAND_TIMEOUT_SECONDS=20`：本地 sandbox 命令最大执行时间。
- `LOCAL_SANDBOX_COMMAND_MAX_OUTPUT_CHARS=12000`：命令输出最大字符数。
- `LOCAL_SANDBOX_ALLOWED_COMMANDS=pwd,ls,dir,cat,type,head,tail,find,grep,rg,mkdir,python,python3,node,npm,pytest`：允许执行的命令名白名单。

LambChat 远程 sandbox 相关参数也已保留：

- `ENABLE_SANDBOX`
- `SANDBOX_PLATFORM=daytona|e2b`
- `DAYTONA_API_KEY`
- `DAYTONA_SERVER_URL`
- `DAYTONA_TIMEOUT`
- `DAYTONA_IMAGE`
- `DAYTONA_AUTO_STOP_INTERVAL`
- `DAYTONA_AUTO_ARCHIVE_INTERVAL`
- `DAYTONA_AUTO_DELETE_INTERVAL`
- `E2B_API_KEY`
- `E2B_TEMPLATE`
- `E2B_TIMEOUT`
- `E2B_AUTO_PAUSE`
- `E2B_AUTO_RESUME`
- `SANDBOX_GREP_TIMEOUT`
- `SANDBOX_MCP_REBUILD_CONCURRENCY`

## 5. 和 LambChat 仍然不同的地方

当前 LocalAgent 默认 Docker 路径仍是本地 runtime，不是完整 LambChat 远程 sandbox：

- 本地 sandbox 是文件系统边界，不是 Daytona/E2B 级别的进程/容器隔离。
- `sandbox_execute` 是受控命令白名单，不是 DeepAgents backend 的完整 `execute` 能力。
- sandbox MCP 的 `mcporter` 文件已经搬入，但本地 runtime 默认没有在 sandbox 内安装和运行 `mcporter`。
- 完整的 DeepAgents middleware 链，如 `SandboxMCPMiddleware`、`EnvVarPromptMiddleware`、`ToolSearchMiddleware`，在 deepagents 路径中保留，本地 httpx runtime 只做轻量对齐。

面试时不要夸大成“已经完整复刻 Daytona/E2B 沙箱”。准确讲法是：当前实现了 LambChat 风格的 sandbox 生命周期、工具边界、事件观测和参数配置，并保留远程 sandbox backend 扩展路径；本地默认实现选择安全白名单执行，便于学习和演示。

## 6. 面试讲法

可以这样讲：

```text
我把 sandbox 拆成三层：生命周期层、工具层和执行安全层。生命周期由 TaskManager 在 SearchAgent run 开始时创建，并通过 Presenter 发出 sandbox:starting / sandbox:ready 事件；工具层把 list/read/write/mkdir/search/execute 暴露成 OpenAI tool schema；执行安全层限制 cwd 不得逃逸 sandbox root，命令采用 shell=False 的白名单执行，并加 timeout 和输出截断。这样既能展示 LambChat 的 sandbox 工程思想，又不会在本地 demo 中把任意系统命令暴露给模型。
```

