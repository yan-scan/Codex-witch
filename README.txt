Codex Switch Manager V3.0 Qt
===========================
安装：关闭旧助手，在原 Conda 环境运行 bash install.sh。
安装器使用系统 Python 创建独立 Qt 虚拟环境，联网安装 PySide6-Essentials 6.8.3（包含 QtCore/Gui/Widgets）。不会修改 Conda 的依赖。若系统没有 venv，安装 python3-venv。若 xcb 插件缺依赖，安装 libxcb-cursor0 libxkbcommon-x11-0 libxcb-xinerama0 libegl1。
运行：~/.local/bin/codex-switch-gui --demo （模拟数据，不运行后端）
正式：~/.local/bin/codex-switch-gui
回退：~/.local/bin/codex-switch-gui-v2.4
后端版本检测采用最低版本门槛（codex-cli 0.166.0-alpha.5.1），不再锁死单一版本。跨 Provider 迁移使用 app-server thread/fork：复制完整历史并创建新的 Session ID，原始会话和原 ID 保持不变；不再使用 thread/resume 修改原会话 Provider。Qt 界面使用 QStackedWidget、QTableView/QAbstractTableModel、QSortFilterProxyModel、QProcess。会话标题显示折叠换行，原始标题在详情中保留。窗口大小改变不重建表格或运行后端。
切换前保存任务、关闭客户端。若启用退出客户端，确认 SIGTERM 后等待客户端退出，再点击切换。切换后可重启已记录的客户端。系统托盘依赖桌面支持，无法保证 GNOME 的显示。默认保留最新一份受管理备份，清理旧版备份需确认。恢复备份保留当前认证，但历史回退；旧目录另存。不要删除未知目录或独立备份。
官方登录通过浏览器。切换前自动备份；目标认证验证通过后才开始分支迁移。每个新分支会检查目标 Provider、数据库记录及可读取的历史 turn。任一分支失败会自动从操作前备份恢复整个 ~/.codex（配置、认证、数据库和历史文件），并恢复分支映射。成功的分支映射保存在 ~/.codex-switch/fork-migrations.json，用于避免重复创建。切换方向反转时，会从当前 Provider 的分支再创建新的分支；各代原会话均保留。中转站续聊会把复制的历史内容发送给第三方，请先确认隐私与服务条款。
测试说明：离线后端测试覆盖 codex-cli 0.177.4 版本解析、模拟 thread/fork 与 thread/turns/list、双向分支迁移、重复迁移保护、批次中途失败后的完整回滚、账号绑定保护。测试使用模拟 CLI，不等同于在真实 ChatGPT 桌面端及中转站上完成联调。当前构建环境缺少 PySide6，且网络无法安装依赖，因此没有实际 Qt 图形运行验证。安装器先验证 Qt 能启动，再替换入口。真实认证与界面流畅度需在 Ubuntu 实机验证。


会话详情：从 ~/.codex/sessions/ 与 archived_sessions/ 中只读读取对应 rollout-<Session ID>.jsonl，展示用户/助手文本消息；不修改原始历史文件。若新版 JSONL 结构不匹配，会提示未识别消息结构。

2026-12-18 reverse-migration compatibility fix:
- Official ChatGPT may assign creator_user_id / creator_account_id to a newly forked thread.
  These IDs are treated as expected ownership metadata for a manager-created official child,
  not as a reason to reject the fork.
- Original account-bound threads remain protected.
- Only children recorded in the verified fork migration manifest may bypass the account-bound
  exclusion for a later reverse migration.
- Relay API-key forks are still rejected if they unexpectedly carry ChatGPT account binding.
- Archived fork results are always rejected and the enclosing switch transaction rolls back.


聊天记录分页继承兼容（0.177.4）
--------------------------------
Codex thread/fork 可能生成 history_mode=paginated 的 JSONL 分支文件。
此类文件通过 session_meta.payload.history_base.thread_id 引用父会话，
并以 end_ordinal_exclusive / end_byte_offset 指定继承边界。
会话详情读取器会递归解析父会话历史，再追加当前分支自身的消息；
如果父会话文件缺失，会明确报出缺失的父 Session ID，不会误报为
普通消息格式不兼容。原始 JSONL 文件仅以只读方式打开。
回归测试：python3 tests/test_pagination.py
