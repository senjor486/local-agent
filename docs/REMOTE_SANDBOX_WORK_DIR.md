# Remote Sandbox Work Dir 对齐说明

这版把 LocalAgent 的 SearchAgent sandbox 从“只能使用本地 `workspace/sandboxes/...` 目录”扩展成了 LambChat 风格的可切换 work_dir：

```text
SearchAgent run
-> TaskManager 发出 sandbox:starting
-> LOCAL_SEARCH_SANDBOX_BACKEND 判断使用 local 还是 remote
-> remote: SessionSandboxManager 创建/复用 Daytona 或 E2B sandbox
-> 返回 CompositeBackend + 远程 work_dir
-> sandbox_* tools 通过 backend 在远程 work_dir 内读写/执行
-> reveal_project 将远程项目下载到 artifact cache
-> 前端通过 /api/artifacts/{id}/preview/ 预览网页
```

## 关键参数

- `LOCAL_SEARCH_SANDBOX_ENABLED=true`：SearchAgent 是否启用 sandbox。
- `LOCAL_SEARCH_SANDBOX_BACKEND=auto|local|remote`：`auto` 表示 `ENABLE_SANDBOX=true` 时优先远程，否则本地；`remote` 表示强制远程，创建失败直接报错；`local` 表示只用本地目录。
- `ENABLE_SANDBOX=true`：开启 LambChat 风格远程 sandbox。
- `SANDBOX_PLATFORM=daytona|e2b`：选择远程隔离平台。
- `DAYTONA_API_KEY` / `DAYTONA_SERVER_URL`：Daytona 凭证。
- `E2B_API_KEY` / `E2B_TEMPLATE` / `E2B_TIMEOUT`：E2B 凭证和模板。
- `LOCAL_SANDBOX_ALLOWED_COMMANDS`：允许模型在 sandbox 内执行的命令白名单。

Docker 默认仍然是 `ENABLE_SANDBOX=false`，这是为了无凭证本地演示能直接启动。要强制使用 Daytona/E2B：

```env
ENABLE_SANDBOX=true
LOCAL_SEARCH_SANDBOX_BACKEND=remote
SANDBOX_PLATFORM=e2b
E2B_API_KEY=你的 E2B key
```

或：

```env
ENABLE_SANDBOX=true
LOCAL_SEARCH_SANDBOX_BACKEND=remote
SANDBOX_PLATFORM=daytona
DAYTONA_API_KEY=你的 Daytona key
DAYTONA_SERVER_URL=你的 Daytona server
```

## 工具如何落到远程 work_dir

`src/infra/local_sandbox_runtime.py` 新增了 `SandboxRuntime`，统一封装本地和远程两种后端。

- 本地模式：直接操作项目内的 `workspace/sandboxes/{user_id}/{session_id}`。
- 远程模式：拿 `SessionSandboxManager.get_or_create()` 返回的 `CompositeBackend.default`，使用 `aexecute()`、`adownload_files()`、`aupload_files()` 操作 Daytona/E2B。
- 路径安全：无论本地还是远程，所有相对路径都会被限制在当前 `work_dir` 内，禁止逃逸到宿主机或远程系统的其他目录。
- 命令安全：仍然检查 `LOCAL_SANDBOX_ALLOWED_COMMANDS`，远程执行时会先 `cd work_dir/cwd`，再执行白名单命令。

## reveal_project 如何预览远程网页

LambChat 里生成网页后通常会通过 reveal 工具把 sandbox 里的项目暴露给前端。LocalAgent 当前没有对象存储，所以做了一个本地等价实现：

```text
远程 work_dir/project
-> find 列出最多 240 个文件
-> adownload_files 下载到 workspace/artifact_cache/{artifact_id}/project
-> MongoDB local_artifacts 记录 artifact 元数据
-> /api/artifacts/{artifact_id}/preview/ 返回 index.html
```

这样模型在 Daytona/E2B 里生成 `index.html`、CSS、JS 后，只要调用 `reveal_project(project_path="xxx")`，前端就能展示“打开预览”。

## 和 LambChat 的差异

当前已经对齐了“远程 sandbox work_dir + backend 文件操作 + reveal 预览”这条主链路，但还有两个差异要诚实说明：

- LocalAgent 的轻量 httpx runtime 不是完整 DeepAgents middleware 链；完整 LambChat 的 `SandboxMCPMiddleware`、更复杂的 tool search 和 subagent 调度仍主要在 deepagents 路径里。
- 远程 `sandbox_execute` 仍保留命令白名单，比 LambChat 的完整 shell 工具更保守，适合本地学习和面试 demo，避免把任意命令完全交给模型。

## 面试讲法

可以这样讲：

```text
我把 sandbox 做成 runtime abstraction，而不是把工具直接绑死到本地路径。TaskManager 在 SearchAgent run 开始时创建 sandbox runtime：如果开启 ENABLE_SANDBOX，就通过 SessionSandboxManager 复用或创建 Daytona/E2B，并把远程 work_dir 注入模型上下文；如果没有远程凭证，则可以回退本地 sandbox。工具层只依赖 SandboxRuntime，所以 list/read/write/mkdir/search/execute/reveal_project 对本地和远程是一套接口。生成网页时，reveal_project 会把远程 work_dir 里的项目 materialize 到 artifact cache，并记录到 MongoDB，前端再通过 artifact preview URL 展示页面。
```

