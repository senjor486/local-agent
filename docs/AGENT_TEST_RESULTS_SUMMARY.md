# LocalAgent 测试结果总结

本文汇总了我在本项目历史请求中实际用于验证 Agent 的测试，重点保留“测了什么、结果如何、暴露了什么问题、最后怎么处理”的结论。

## 已验证通过

- `fast` Agent 的基础流式输出可用，`task:status`、`message:chunk`、`done` 事件能正常落库并推送到前端。
- `search` Agent 的 Daytona 远程沙箱已可用，`sandbox:starting`、`sandbox:ready` 能正常出现，且可在远程 `work_dir` 中执行命令。
- Daytona 连接问题已定位并修复：容器内直连会出现 TLS EOF，后来通过宿主机 CONNECT 代理 + SDK 显式 proxy 注入解决。
- LLM API 已验证可用：`magic666.top/v1/chat/completions` 能返回正常结果，模型名 `gpt-5.4` 生效。
- `reveal_project` / `reveal_file` 的目标是把 sandbox 里的产物转成前端可访问链接，不是沙箱自带能力。
- `project_id` 已能作为 session 归类字段使用，项目列表、会话过滤、解绑/删除项目都走这个字段。

## 典型测试中暴露的问题

- Daytona SDK 不自动读取容器代理变量，导致 `curl` 可通但 sandbox 创建失败，报 `SSLEOFError`。
- 代理配置一开始覆盖了所有 HTTPS 请求，误把 `magic666.top` 也走代理，结果 LLM 请求超时。
- 历史会话恢复曾出现“像新任务”的现象，说明恢复链路里 `resumed_from_run_id`、checkpoint 读取和 session 绑定还需要严格对齐。
- `reveal_file` / `reveal_project` 曾出现路径不可访问、相对路径失效、前端预览打不开的问题，说明交付链路不能只靠 sandbox 内文件路径。
- MCP 曾出现“配置保存了但工具没加载”“API key 被错误写入 env_keys”“stdio / streamable HTTP / sandbox 三类接入未完全区分”的情况。
- Skill 曾出现导入失败、文件树折叠/展开不完整、无法自动进入上下文的问题，说明 Skill 需要完整的导入、读取和提示词注入链路。
- Team Agent 曾出现“选择了 team 但仍由单模型一步完成”“没有真正产生 create team / task / subagent 协作事件”的问题。

## 现在的结论

- 沙箱链路已经打通，当前可稳定使用 Daytona。
- LLM 链路已经打通，模型 API 可以正常返回。
- LocalAgent 的工程化能力测试重点已经从“能不能跑”转向“事件流是否完整、恢复是否正确、工具是否真的触发、交付是否可预览”。
- 后续最值得继续回归测试的点是：
  - Search/Team 的真实多步骤协作。
  - MCP 动态加载和 sandbox MCP 触发。
  - Skill 导入后是否稳定进入上下文。
  - 历史会话恢复是否严格复用旧上下文，而不是新开任务。
  - reveal 链路是否始终返回前端可点击的结果。

## 建议的验收顺序

- 先验证健康检查、登录和基础聊天。
- 再验证 Search Agent 的 sandbox、tool timeline、checkpoint、reveal。
- 再验证 MCP 和 Skill 的导入与触发。
- 最后验证 Team Agent 的真实协作、create team、subagent 和恢复。

