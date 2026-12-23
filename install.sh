#!/usr/bin/env bash
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")"
ROOT="$HOME/.codex-switch"
BACKEND="$(command -v python3)"
if [[ -s "$ROOT/scripts/backend-python.txt" ]]; then BACKEND="$(cat "$ROOT/scripts/backend-python.txt")"; fi
"$BACKEND" -c 'import sys,tomllib; assert sys.version_info >= (3,11)' || { echo '请在原先已验证的 Python 3.11+ Conda 环境中运行安装器'; exit 1; }
BACKEND="$("$BACKEND" -c 'import sys; print(sys.executable)')"
mkdir -p "$ROOT/releases" "$HOME/.local/bin" "$HOME/.local/share/applications" "$HOME/.local/share/icons/hicolor/128x128/apps"
# Separate GUI dependencies. No package changes in the backend environment.
VENV="$ROOT/qt-venv-6.8.3"
if [[ ! -x "$VENV/bin/python" ]]; then /usr/bin/python3 -m venv "$VENV" || { echo '请先执行 sudo apt install python3-venv，再重新运行安装。'; exit 1; }; fi
clean=(env -u LD_LIBRARY_PATH -u PYTHONPATH -u PYTHONHOME -u QT_PLUGIN_PATH -u QT_QPA_PLATFORM_PLUGIN_PATH -u QT_QPA_PLATFORM -u QML2_IMPORT_PATH -u CONDA_PREFIX -u CONDA_DEFAULT_ENV -u FONTCONFIG_FILE -u FONTCONFIG_PATH)
"${clean[@]}" "$VENV/bin/python" -c 'import PySide6; assert PySide6.__version__ == "6.8.3"' 2>/dev/null || "${clean[@]}" "$VENV/bin/python" -m pip install 'PySide6-Essentials==6.8.3'
# Verify Qt can initialize in the actual desktop before changing launcher.
"${clean[@]}" "$VENV/bin/python" -c 'from PySide6.QtWidgets import QApplication; a=QApplication([]); print("Qt 图形环境检查通过")' || { echo 'Qt 启动失败。Ubuntu 22.04 可安装 sudo apt install libxcb-cursor0 libxkbcommon-x11-0 libxcb-xinerama0 libegl1，再重试。原启动入口未修改。'; exit 1; }
"$BACKEND" - "$BACKEND" "$VENV/bin/python" <<'PY'
import pathlib, sys, shlex, tempfile, shutil, os, datetime
h=pathlib.Path.home(); root=h/'.codex-switch'; bin=h/'.local/bin'; old=bin/'codex-switch-gui'; rel=root/'releases'/('v3.0-'+datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
for f in ('codex_gui_qt.py','manager_v2.py','codex_sync.py'): compile(pathlib.Path(f).read_text(),f,'exec')
rel.mkdir(mode=0o700)
for f in ('codex_gui_qt.py','manager_v2.py','codex_sync.py','icon.png','icon.svg','README.txt'):
    shutil.copy2(f,rel/f); (rel/f).chmod(0o600)
if old.exists():
    fallback=bin/'codex-switch-gui-v2.4'
    if not fallback.exists(): shutil.copy2(old,fallback)
cmd=['env']+[x for k in ('LD_LIBRARY_PATH','PYTHONPATH','PYTHONHOME','QT_PLUGIN_PATH','QT_QPA_PLATFORM_PLUGIN_PATH','QT_QPA_PLATFORM','QML2_IMPORT_PATH','CONDA_PREFIX','CONDA_DEFAULT_ENV','FONTCONFIG_FILE','FONTCONFIG_PATH','CODEX_SWITCH_BACKEND_PYTHON') for x in ('-u',k)]+['CSM_BACKEND_PYTHON='+sys.argv[1],sys.argv[2],str(rel/'codex_gui_qt.py')]
def write(p,data,mode):
    fd,tmp=tempfile.mkstemp(dir=p.parent); os.fchmod(fd,mode)
    with os.fdopen(fd,'w') as f:f.write(data)
    os.replace(tmp,p)
write(old,'#!/bin/sh\nexec '+' '.join(map(shlex.quote,cmd))+' "$@"\n',0o700)
icon=h/'.local/share/icons/hicolor/128x128/apps/codex-switch-manager.png'; shutil.copy2(rel/'icon.png',icon); icon.chmod(0o644)
q=str(old).replace('\\','\\\\').replace('"','\\"').replace('%','%%')
write(h/'.local/share/applications/codex-switch-manager.desktop','[Desktop Entry]\nType=Application\nName=Codex 会话切换助手\nComment=本地 Codex 会话管理\nExec="'+q+'"\nIcon=codex-switch-manager\nTerminal=false\nCategories=Utility;Development;\nStartupNotify=true\n',0o644)
print('V3.0 Qt 安装完成：',rel)
PY
echo '原聊天记录、认证配置和备份未修改。运行 ~/.local/bin/codex-switch-gui --demo 预览。'
