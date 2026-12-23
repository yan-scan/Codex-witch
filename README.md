# Codex Switch Manager V3.0

Ubuntu 桌面工具，用于管理 Codex CLI 的 Provider 和会话。

## 环境要求

- Ubuntu 图形桌面及 Git
- 已安装 Codex CLI（最低版本 `0.166.0-alpha.5.1`）
- 后端使用 Python 3.11 或更高版本；系统 Python 需支持 `venv`
- 安装时需要联网下载 PySide6-Essentials 6.8.3
- `lsof`，用于检查相关进程和文件占用

可先安装系统依赖：

```bash
sudo apt update
sudo apt install git python3-venv lsof
```

如果系统默认的 `python3` 低于 3.11，请先准备 Python 3.11+ 环境（例如原有 Conda 环境），并在该环境中执行安装。安装器使用系统 Python 创建独立的 Qt 虚拟环境，不会修改 Conda 环境的依赖。

## 拉取并安装

```bash
git clone https://github.com/yan-scan/Codex-witch.git
cd Codex-witch
bash install.sh
```

安装前请关闭旧版助手。安装器会检查 Qt 图形环境，然后创建启动入口和桌面应用快捷方式，因此需要在 Ubuntu 图形桌面会话中运行。

如果 Qt 提示缺少 xcb 相关依赖，可安装后重试：

```bash
sudo apt install libxcb-cursor0 libxkbcommon-x11-0 libxcb-xinerama0 libegl1
bash install.sh
```

## 启动

```bash
# 使用模拟数据预览，不连接后端
~/.local/bin/codex-switch-gui --demo

# 正常启动
~/.local/bin/codex-switch-gui
```

也可以在应用菜单中打开“Codex 会话切换助手”。如果之前安装过旧版，安装器会在符合条件时保留 `~/.local/bin/codex-switch-gui-v2.4` 回退入口。

## 更新

在仓库目录中拉取更新并重新运行安装器：

```bash
git pull
bash install.sh
```

切换 Provider 前请保存工作并关闭相关 Codex 客户端。更多会话迁移、备份和兼容性说明见 [README.txt](README.txt)。请勿将个人认证文件、API 密钥、会话历史或本地备份提交到仓库。
