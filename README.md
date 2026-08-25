# LocalAgent

LocalAgent 是一个面向通用 LLM Agent 场景的 Agent Runtime 与 Web 工作台。它把模型调用、任务生命周期、工具执行、远程沙箱、持久化、流式事件和文件交付组织在一条可观测的运行链路中。

## 核心能力

- **三类 Agent**：`Fast` 适合普通对话和轻量任务；`Search` 适合规划、搜索、文件操作和沙箱执行；`Team` 负责角色拆分、子任务执行和结果汇总。
- **Persona 角色系统**：支持角色创建、编辑、复制、收藏、置顶和使用，并将角色配置注入 `Fast`、`Search` 和 `Team` Agent。
- **Agent Runtime**：基于 LangGraph 组织状态流转，使用 DeepAgents 提供规划、Todo、工具和长任务执行能力。
- **任务生命周期**：记录 `session_id`、`run_id` 和任务状态，支持运行、取消、失败、重试和从 checkpoint 恢复。
- **持久化与缓存**：MongoDB 保存用户、项目、会话、消息、事件、运行记录、Store 和 checkpoint；Redis 用于缓存、事件分发、心跳和任务协调。
- **流式事件**：通过 SSE 推送模型文本、计划、Todo、工具调用、沙箱状态、错误和任务状态，前端实时展示运行过程。
- **工具扩展**：支持内置工具、MCP 服务和按需加载的工具索引，兼容 stdio/sandbox 与 Streamable HTTP 类型的 MCP 配置。
- **Skill 管理**：支持 Skill 导入、启停、多文件树查看和编辑，并在 Agent 需要时加载匹配内容。
- **远程沙箱**：支持 Daytona 和 E2B，为文件读写、命令执行、项目生成和预览提供隔离的 `work_dir`。
- **文件交付**：支持上传、图片输入、图片生成、`reveal_file`、`reveal_project`、下载和项目预览。
- **模型配置**：前端可以配置多个模型，分别设置 URL、API Key、模型名和启用状态。
- **Web 工作台**：管理项目、会话、运行记录、模型、MCP、Skill、Team、记忆和生成产物。

## Persona 角色系统

Persona 用于将一组可复用的角色设定绑定到聊天运行中，包含名称、头像、描述、标签、系统提示词、开场问题和允许使用的 Skill。用户可以在角色广场创建和管理自己的 Persona，也可以使用管理员发布的公共 Persona。

使用 Persona 发起会话时，LocalAgent 会生成不可变的 Persona Snapshot 并保存到 Session metadata；后续恢复历史会话时继续使用原始快照，避免角色修改影响既有对话。Persona 的系统提示词会注入 Agent Runtime，绑定的 Skill 则作为白名单参与加载；Team 模式还支持为不同团队成员配置不同 Persona。

## 技术栈

- Python 3.12+
- FastAPI、Uvicorn、SSE
- LangGraph、DeepAgents、LangChain
- MongoDB、Redis
- MCP、Daytona、E2B
- HTML/CSS/JavaScript 前端工作台
- Docker Compose

## 目录结构

```text
LocalAgent/
├─ main.py                         # 服务启动入口
├─ src/                            # Agent、API、基础设施和运行时协议
├─ frontend/                       # Web 工作台静态资源
├─ tests/                          # 分层测试
├─ scripts/                        # 启动和维护脚本
├─ docker-compose.yml              # LocalAgent、MongoDB、Redis
├─ Dockerfile
├─ requirements.txt
├─ pyproject.toml
└─ .env.example
```

## Docker 启动

推荐使用 Docker Compose，MongoDB 和 Redis 会一并启动：

```powershell
copy .env.example .env
docker compose up -d --build
```

启动后访问：

- Web 工作台：<http://localhost:8001>
- API 文档：<http://localhost:8001/docs>
- 健康检查：<http://localhost:8001/api/health>

查看容器状态和日志：

```powershell
docker compose ps
docker compose logs -f localagent
```

停止服务但保留数据卷：

```powershell
docker compose down
```

确认不再需要历史会话和运行数据后，才删除数据卷：

```powershell
docker compose down -v
```

## 配置说明

先复制 `.env.example` 为 `.env`，至少配置模型 API：

```dotenv
LOCAL_LLM_API_BASE=https://your-openai-compatible-endpoint/v1
LOCAL_LLM_API_KEY=your-api-key
LOCAL_LLM_MODEL=your-model-name
```

常用配置包括：

- `MONGODB_URL`
- `MONGODB_DB`
- `JWT_SECRET_KEY`
- `DEFAULT_ADMIN_USERNAME`
- `DEFAULT_ADMIN_PASSWORD`
- `LOCAL_LLM_API_BASE`
- `REDIS_URL`：Redis 地址；Compose 内部使用 `redis://redis:6379/0`。
- `ENABLE_MCP`、`ENABLE_SKILLS`、`ENABLE_MEMORY`：MCP、Skill 和记忆功能开关。
- `ENABLE_SANDBOX`、`SANDBOX_PLATFORM`：沙箱开关及 Daytona/E2B 后端选择。
- `DAYTONA_API_KEY`、`DAYTONA_SERVER_URL`：使用 Daytona 时的连接配置。
- `IMAGE_GENERATION_API_KEY`、`IMAGE_GENERATION_BASE_URL`、`IMAGE_GENERATION_MODEL`：图片生成配置。
- `CHAT_RATE_LIMIT_PER_MINUTE`、`CHAT_RATE_LIMIT_WINDOW_SECONDS`：单用户聊天入口限流。
- `TASK_GLOBAL_MAX_CONCURRENT`：所有用户共享的 Agent 全局并发上限，`0` 表示不限制。
- `MONGODB_POOL_MIN_SIZE`、`MONGODB_POOL_MAX_SIZE`：MongoDB 连接池大小。
- `REDIS_MAX_CONNECTIONS`、`REDIS_SOCKET_TIMEOUT_SECONDS`：Redis 连接池和超时参数。

远程沙箱不可用时，Search/Team 任务会按配置返回实际错误；生产环境不要把真实密钥提交到 Git。`.env` 已被 `.gitignore` 忽略，公开仓库前还应检查提交历史和日志中是否残留密钥。

## 本地开发

需要 Python 3.12+ 和 MongoDB、Redis：

```powershell
uv sync
copy .env.example .env
uv run python main.py
```

本地启动时默认使用 `main.py` 中配置的端口；Docker 启动时通过 Compose 将容器 `8000` 映射为宿主机 `8001`。

## 测试

运行全部测试：

```powershell
uv run pytest -q
```

也可以使用 Docker 测试 profile：

```powershell
docker compose --profile test run --rm localagent-test
```

测试覆盖运行时协议、任务状态机、事件协议、MongoDB/Redis 契约、MCP 权限、文件交付、部署配置和 API 路由。当前本地基线为 `24 passed, 5 warnings`；warnings 需要结合当前依赖版本和测试输出进一步判断，不应直接当作失败。

## 多人并发部署建议

当前 Compose 默认将 API 和嵌入式 ARQ Worker 放在同一个容器中，适合本地和小规模共享。多人生产部署时，建议将 API、Agent Worker、MongoDB 和 Redis 拆成独立服务，并将 `ARQ_EMBEDDED_WORKER=false`，再通过多个 Worker 实例横向扩展。聊天入口已经通过 Redis 共享限流、用户级并发槽位、全局并发上限和心跳清理来避免单个用户或单个实例耗尽资源。

## 安全边界

- 不要提交 `.env`、API Key、上传文件、沙箱工作区和数据库数据。
- 生产环境必须修改 `JWT_SECRET_KEY`、默认管理员密码和 MCP 加密盐。
- 沙箱命令通过允许列表、超时和输出长度限制控制；MCP、Skill 和文件能力还受到用户权限与启用状态约束。
- 公开 GitHub 仓库前，如果密钥曾经出现在聊天、终端或提交历史中，应立即撤销并重新生成。
