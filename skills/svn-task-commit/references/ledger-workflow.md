# 日常任务台账命令

从目标 SVN 工作副本执行。脚本按工作副本路径与仓库 UUID 隔离台账；可附 `--svn <svn.exe>`、`--store <工作副本外目录>`。Python 仅使用标准库。本机 SVN 不在 PATH 时可使用 `~/.codex/tools/svn-1.15.0/bin/svn.exe`。

```powershell
$svnTaskScript = Join-Path $env:USERPROFILE '.agents/skills/svn-task-commit/scripts/task_ledger.py'
python $svnTaskScript --working-copy . show
python $svnTaskScript --working-copy . start --title '修复输入校验'
python $svnTaskScript --working-copy . track --task <task-id> --path src/validation.ts --reason '补齐边界校验'
python $svnTaskScript --working-copy . track --task <task-id> --path old.ts --path new.ts --reason '按任务重命名职责模块'
python $svnTaskScript --working-copy . note --task <task-id> --message-file <UTF-8说明文件> --validation '定向测试通过；实际画面未验证'
python $svnTaskScript --working-copy . show --task <task-id>
```

保留 `start` 返回的任务 ID。同一任务续做沿用；已有改动补登记时说明来源，不能伪称有修改前基线，不自动采用其他任务的改动。`track --files-from <JSON文件>` 可导入相对路径数组或含 `path` 的对象数组。`exclude --task <ID> --path <文件> --reason <原因>` 只取消归属，不回滚文件。

用户说“提交”时，根据当前任务台账准备文件和日志；对确实新增的任务文件按精确路径执行 `svn add`，必要的新父目录使用 `--depth empty`，并更新相关路径的 `track`。随后运行：

```powershell
python $svnTaskScript --working-copy . prepare --task <task-id>
```

此命令通过精确文件参数和日志文件打开 TortoiseSVN 提交页面，预选文件并填写日志。启动成功后在聊天中说明传给页面的文件，然后结束；最终提交由用户点击。不要追加窗口截图、勾选或日志核验，不追踪后续提交结果，不调用回执核对或审计脚本。保留准备脚本内部为生成明确提交范围所需的检查；准备失败时说明实际错误，不声称窗口已打开。

台账状态按实际来源解读：`clean_unverified` 仅是脚本内部状态，不代表已提交，也不触发补充核验。用户反馈的提交结果可记录到工作记录，注明来源；不为清空待提交项而运行核验或直接修改数据库。

SQLite 为台账数据来源，`tasks.md` 为派生视图。数据保持在工作副本外，不提交台账、依赖或构建缓存。
