# LocalAgent

LocalAgent 是一个本地 AI Agent 平台原型，重点在于 Agent Runtime、会话持久化、SSE 流式输出、JWT 鉴权和基础前端工作台。

## 功能

- 基于 FastAPI 提供本地 Agent 服务
- 支持 JWT 登录鉴权
- 自动创建默认演示账号
- 支持聊天会话、消息和运行记录的本地持久化
- 支持 SSE 流式输出 Agent 响应
- 内置 `fast` 和 `search` 两个基础 Agent
- 提供由 FastAPI 托管的简单前端页面
- 使用 MongoDB 保存用户、会话、运行、消息、事件和用户设置

## 目录结构

```text
LocalAgent/
├─ main.py
├─ pyproject.toml
├─ requirements.txt
├─ .env.example
├─ frontend/
├─ src/
├─ tests/
├─ scripts/
└─ data/
```

## 运行要求

- Windows
- Python 3.12+
- `uv`
- MongoDB

## 快速开始

1. 复制环境变量文件：

```powershell
copy .env.example .env
```

2. 安装依赖：

```powershell
uv sync
```

3. 启动项目：

```powershell
uv run python main.py
```

## 配置说明

主要配置放在 `.env` 中，常用项包括：

- `MONGODB_URL`
- `MONGODB_DB`
- `JWT_SECRET_KEY`
- `DEFAULT_ADMIN_USERNAME`
- `DEFAULT_ADMIN_PASSWORD`
- `LOCAL_LLM_API_BASE`
- `LOCAL_LLM_API_KEY`

`.env.example` 已经提供了完整示例，建议直接复制后再修改。

## 开发说明

- `src/` 是核心后端代码
- `frontend/` 是前端静态资源
- `tests/` 是测试代码
- `scripts/` 放开发脚本和辅助工具

## 注意事项

- 不要把 `.env`、`.venv`、`data/`、`uploads/` 这类运行产物提交到 GitHub
- 如果要公开仓库，先检查密钥、接口地址和默认账号密码

