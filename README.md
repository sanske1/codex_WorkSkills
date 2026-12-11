# Codex Work Skills

可在不同电脑和公司环境中复用的个人工作方法。仓库保存通用流程、脚本和空白模板，实际公司环境与业务资料保留在本地。

## 技能目录

| Skill | 方法 | 需要的本地环境 |
| --- | --- | --- |
| [engineering-workflow](skills/engineering-workflow/SKILL.md) | 按任务类型执行，融合兼容性、通用性、日志、复用、检索及独立复核 | 复用项目现有工具；可选文件快照脚本需要 Python 3.9+ |
| [issue-triage](skills/issue-triage/SKILL.md) | 记录现场 → 核对日志 → 追踪链路 → 隔离复现 → 证据交接 | 目标项目、版本、日志入口和允许的复现方式 |
| [svn-task-commit](skills/svn-task-commit/SKILL.md) | 随实际改动维护任务台账，提交时打开预选文件、填好日志的窗口 | Windows、Python 3.9+、SVN CLI、TortoiseSVN |
| [worklog](skills/worklog/SKILL.md) | 分任务持续记录需求、进展、结果、验证与待办 | 本地工作记录目录 |
| [save-project-plan](skills/save-project-plan/SKILL.md) | 按日期和类别保存讨论方案，区分决定、事实和建议 | 本地方案目录 |
| [rag-injection](skills/rag-injection/SKILL.md) | 用已配置的知识库辅助核对授权范围内的风险证据 | Node.js 22+、Milvus REST、Ollama 和已有语料 |

## 新电脑安装

1. 克隆或下载本仓库。
2. 挑选需要的 `skills/<名称>` 文件夹，复制到 `%USERPROFILE%/.agents/skills/`，确保 `<名称>/SKILL.md` 直接位于该目录下。已有同名 Skill 时先备份并核对，避免重复安装。
3. 在 Codex 中确认 Skill 已发现；未出现时重启。可明确写 `$issue-triage` 等名称调用。
4. 按 [本地适配说明](LOCAL-SETUP.md) 配置当前公司的项目与工具。需要持续启用台账或工作记录时，把 [规则片段](AGENTS-snippet.md) 合并到项目既有 `AGENTS.md`，不要覆盖原规则。

## 工程方法常驻入口

先安装 `engineering-workflow`，再把 [短工程入口](AGENTS-engineering.md) 合并到个人全局 `~/.codex/AGENTS.md`（跨项目使用），或项目已有 `AGENTS.md`（仅当前项目使用）。它负责触发和结束规则，详细流程由 Skill 按任务读取；不要求输出完整思维链，也不是后台监听服务。

安装前备份原指令。已有 `BEGIN CODEX ENGINEERING STANDARD` / `END CODEX ENGINEERING STANDARD` 标记时，核对本 Skill 是否保留原规则后只替换对应块，保留块外的授权、提交、工作记录及公司约定；没有标记时合并片段，避免重复规则。Skill 名称的自动匹配不保证每次都调用，所以持续使用依靠明确入口；检查是否真正执行仍以实际记录为准。

当前工程流程版本为1.0.0。具体需求实现、故障、性能、重构和迁移分别有路径；纯文案使用简化流程。外部线索按社交媒体→社区→GitHub→官方发现，契约核对允许提前查权威资料；离线和禁止外发时使用获准本地来源。其他AI仅按风险和未决分歧触发，独立代理同模型不能声称跨模型复核。

当前版本使用通用 Skill 名称。升级旧安装时，先保留本地配置，再只启用所需版本，更新本地 AGENTS 引用；不自动删除旧 Skill 或迁移用户数据。SVN 的脚本参数与 `~/.codex/svn-tasks/` 台账位置保持不变。

本地发现目录参考 [OpenAI 官方文档](https://learn.chatgpt.com/docs/build-skills)。

## 信息边界

本仓库不保存公司/客户名称、内部域名、IP或拓扑、内部仓库与源码路径、真实日志、业务数据、排查报告、工作记录、任务数据库、凭据及部署历史。示例服务仅使用本机地址，示例文件路径不对应真实项目。

实际排查证据、公司配置和工作产物保存到获准的本地位置；需外发时另做最小脱敏摘要。`.gitignore` 仅是辅助，提交前仍需检查实际文件；不得把 `.local` 文件或凭据强制加入仓库。

## 验证范围

- Skill 格式、UTF-8、本地引用及脚本语法检查。
- 可选 [文件快照工具](skills/engineering-workflow/references/file-snapshot.md) 有独立测试：列出的文件内容/存在性变化由程序处理，结果不代表环境未变化或测试可跳过。运行 `python -B -m unittest discover -s skills/engineering-workflow/scripts -p test_file_snapshot.py -v`；系统不允许创建符号链接时对应实际链接用例会跳过，需如实记录。
- SVN 原有24项测试使用独立本地仓库，不操作业务仓库；测试工具可通过 PATH 或 SVN_TEST_EXE、SVNADMIN_TEST_EXE 指定。
- RAG 原有6项测试使用模拟响应；真实服务连通性和语料可用性由本地配置后验证。
- SVN 提交仍只准备窗口并说明文件，最终提交由用户点击；不自动追踪提交结果。原源码中的审计辅助能力不属于正常交接流程。

不把本机检查通过描述成其他公司环境已经安装或验收。
