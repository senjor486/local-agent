# LocalAgent Skill Design

本文说明 LocalAgent 的 Skill 设计，重点解释 Skill 做了什么、如何导入/编辑、如何进入 Agent 上下文，以及为什么要做成多文件树和 Marketplace。

## 1. Skill 是什么

Skill 是给 Agent 的可复用能力包。它不是普通 prompt 片段，而是一组有结构的文件：

- `SKILL.md`：入口文件，描述这个 Skill 适用于什么任务、触发条件、执行步骤、注意事项。
- 辅助文件：可以是 `scripts/*.py`、`references/*.md`、`templates/*.html`、`examples/*.json` 等，用来承载脚本、模板、参考资料和示例。
- 元数据：Skill 名称、描述、启用状态、来源、文件数量等。

运行时 Agent 不是无脑把所有 Skill 文件塞进 prompt，而是先看到 Skill 列表和描述；当任务匹配某个 Skill 时，再通过 `/skills/{name}/SKILL.md` 读取详细说明。这种方式叫 progressive disclosure，可以减少上下文污染，也更接近工程化 Agent 的做法。

## 2. 当前实现的核心链路

```text
用户设置页导入 Skill
-> settings API 解析单文件 / ZIP / GitHub / Marketplace
-> 写入 UserSettingsService 的兼容配置
-> 同步完整 files 到 MongoDB-backed SkillStorage
-> Agent 启动时加载当前用户启用的 Skills
-> system prompt 只暴露 Skill 名称、描述和 /skills/{name}/SKILL.md 路径
-> Agent 需要时通过文件工具读取 /skills/ 下的具体文件
```

代码入口：

- 前端页面：`frontend/index.html`、`frontend/app.js`、`frontend/styles.css`
- 设置 API：`src/api/routes/settings.py`
- 用户设置兼容层：`src/infra/user_settings.py`
- Skill 存储：`src/infra/skill/storage.py`
- Skill 加载与 prompt：`src/infra/skill/loader.py`
- `/skills/` 虚拟文件系统：`src/infra/backend/skills_store.py`

## 3. Skill 怎么存储

LocalAgent 当前把 Skill 存在 MongoDB 里，而不是本地目录。

每个用户的 Skill 文件按下面的逻辑组织：

```text
skill_files collection
  user_id
  skill_name
  file_path      # 例如 SKILL.md、scripts/build.py
  content        # 文本内容，二进制文件可存引用
```

这样设计的好处：

- 多用户隔离：同名 Skill 可以按用户隔离。
- 多文件支持：一个 Skill 可以包含说明、脚本、模板和参考资料。
- Agent 可读写：DeepAgents backend 可以把 `/skills/` 当作虚拟文件系统。
- 可缓存：启用的 Skill 会进入 Redis 缓存，修改后会 invalidate。
- 可迁移：ZIP、GitHub、Marketplace 都最终写进同一个 SkillStorage。

## 4. 前端 Skill 页现在做了什么

当前 Skill 页包含三块：

- 导入区：支持单个 `SKILL.md`、普通文本文件、ZIP 包、GitHub 仓库。
- 我的 Skills：展示已安装 Skill，可启用/停用、删除、选择编辑。
- 文件树编辑器：选择 Skill 后，左侧显示文件树，右侧编辑当前文件，可新增/删除辅助文件，也可保存整个 Skill。
- Marketplace：展示可安装 Skill，支持搜索、查看文件清单和安装到“我的 Skills”。

多文件编辑现在不是只改前端 textarea，而是会调用后端文件级 API：

- `GET /api/settings/skills/{skill_id}/files`
- `PUT /api/settings/skills/{skill_id}/files/{file_path}`
- `DELETE /api/settings/skills/{skill_id}/files/{file_path}`

保存后会同步：

- UserSettingsService 里的兼容配置
- MongoDB-backed SkillStorage 的真实文件树
- 用户启用/禁用状态
- Redis skill cache 失效

## 5. 导入方式

### 单文件导入

适合只有一个 `SKILL.md` 的简单 Skill。用户填写名称、描述、内容或上传文件，后端会把它转换成：

```text
files = {
  "SKILL.md": content
}
```

### ZIP 导入

适合多文件 Skill。支持常见布局：

```text
repo-main/skills/foo/SKILL.md
repo-main/skills/foo/scripts/tool.py
repo-main/foo/SKILL.md
foo/SKILL.md
```

后端会扫描 ZIP，找到包含 `SKILL.md` 的目录作为 Skill 根目录，并保留辅助文件。前端预览时可以勾选要导入的 Skill。

### GitHub 导入

GitHub 导入本质是下载仓库 ZIP，再走 ZIP 解析流程。前端支持预览仓库内可导入 Skills，并安装选中的 Skill。

### Marketplace 安装

Marketplace 是 MongoDB 里的公共 Skill 索引。它保存 Skill 元数据和文件，用户点击安装时会复制一份到自己的 SkillStorage，并记录安装来源。

## 6. Skill 如何进入上下文

Agent 启动时会加载当前用户启用的 Skill，构造类似下面的提示：

```text
## Skills System
Skills Location: /skills/

Available Skills:
- image-layout: 用于生成电商图片布局
  -> Read /skills/image-layout/SKILL.md for full instructions
```

关键点：

- prompt 只放列表和路径，不直接塞所有文件。
- 模型判断任务是否匹配 Skill。
- 匹配后读取 `SKILL.md`。
- 如果 Skill 有脚本，先通过 `transfer_file` / `transfer_path` 复制到 sandbox，再执行，不能直接 shell 访问 `/skills/`。

这就是 Skill progressive disclosure：先暴露目录，再按需读取详情。

## 7. 和 MCP 的区别

Skill 和 MCP 都是扩展 Agent 能力，但层级不同：

- Skill 是“工作方法”和“任务流程”：告诉 Agent 遇到某类任务应该怎么做。
- MCP 是“外部工具”：给 Agent 增加可调用的 API、数据库、搜索、地图等工具。
- Skill 可以指导 Agent 什么时候调用 MCP，也可以提供脚本模板、检查清单和交付规范。

面试时可以这样讲：

```text
MCP 解决工具接入问题，Skill 解决经验复用和流程固化问题。我的设计里 Skill 是 DB-backed 虚拟文件系统，Agent 通过 progressive disclosure 按需读取，避免上下文爆炸，同时支持用户级隔离、ZIP/GitHub/Marketplace 导入和多文件编辑。
```

## 8. 工程化要点

- 数据源统一：单文件、ZIP、GitHub、Marketplace 最终都写入 SkillStorage。
- UI 不伪装：文件树编辑器保存的是后端真实文件，不只是前端状态。
- 缓存一致性：保存、删除、安装后会让 Skill Redis cache 失效。
- 用户隔离：SkillStorage 使用 `user_id + skill_name + file_path` 作为核心定位。
- 兼容旧数据：UserSettingsService 仍保留单文件字段，但现在会镜像完整 `files`。
- Agent 可观测：前端显示文件数、来源、启用状态，便于确认 Skill 是否真的生效。

## 9. 还可以继续增强的点

- 支持二进制 Skill 资产的可视化上传和预览。
- Marketplace 增加发布、版本、评分、标签过滤和权限管理。
- 文件树增加重命名、目录折叠、diff、撤销和冲突检测。
- Skill 触发日志可视化：显示某次任务是否读取了哪个 Skill 文件。
- 给 Skill 加测试入口，例如运行 `scripts/test.py` 验证脚本可用。

