# 项目内 AI Skills（技能包）

本目录存放给 AI 编码代理（Claude Code / Arena Agent 等）读的 **Skill**，格式遵循
[anthropics/skills](https://github.com/anthropics/skills) 的 `spec/agent-skills-spec.md`：
每个技能是一个目录，内含 `SKILL.md`（YAML frontmatter：`name` / `description`，正文写清何时用、怎么用）。

## 已安装

| 技能 | 来源 | 用途 | 许可 |
|---|---|---|---|
| `webapp-testing/` | anthropics/skills | 用 Playwright 脚本驱动本地前后端，做真实浏览器验收（登录、生成、看片、截图、读 console） | Apache-2.0 |
| `frontend-design/` | anthropics/skills | 前端视觉/交互质量基线（排版、留白、状态设计），配合本项目的 5 套主题使用 | Apache-2.0 |
| `project-code-review/` | 本项目自研 | 四视角代码评审 + 三条红线 + 提交与验证规范，专供本项目重构使用 | 随本仓库 |

`LICENSE.txt` 为上游原始许可（Apache License 2.0），随文件一并保留；上游版权归 Anthropic。
如需升级上游技能，从 [anthropics/skills](https://github.com/anthropics/skills) 对应目录重新拉取覆盖即可。

## 使用方式

- **Claude Code**：在本仓库目录下启动，技能会被自动发现（`.claude/skills/<name>/SKILL.md`）。
- **其他代理/人工**：直接把对应 `SKILL.md` 贴进上下文，或按其"执行步骤"照做。
- `webapp-testing` 依赖 `playwright`（Python）与 Chromium：

```bash
pip install playwright && playwright install chromium
# 例子：前端已在 3000、后端已在 8000 时直接跑脚本
python .claude/skills/webapp-testing/scripts/with_server.py --help
```

## 与项目规则的关系

`AGENT_RULES.md` 是本项目的**硬约束**（内容审核红线、AI 标识、提交规范）。
技能只是"怎么做更好"的方法论，任何技能内容都**不得**覆盖 `AGENT_RULES.md`；
冲突时以 `AGENT_RULES.md` 为准。
