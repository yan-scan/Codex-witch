#!/usr/bin/python3
import sys, os, gi, threading
from pathlib import Path
gi.require_version('Gtk','3.0')
from gi.repository import Gtk, GLib
try:
    gi.require_version('AyatanaAppIndicator3','0.1')
    from gi.repository import AyatanaAppIndicator3 as Indicator
except (ValueError, ImportError):
    gi.require_version('AppIndicator3','0.1')
    from gi.repository import AppIndicator3 as Indicator
icon=Path(__file__).with_name('icon.png')
ind=Indicator.Indicator.new('codex-switch-manager',str(icon),Indicator.IndicatorCategory.APPLICATION_STATUS)
ind.set_icon_full(str(icon),'Codex 会话切换助手'); ind.set_status(Indicator.IndicatorStatus.ACTIVE)
menu=Gtk.Menu()
for label,cmd in [('打开主窗口','show'),('切换到官方','official'),('切换到中转站','relay'),('刷新状态','status'),('退出','quit')]:
    item=Gtk.MenuItem(label=label); item.connect('activate',lambda _,c=cmd:print(c,flush=True)); menu.append(item)
menu.show_all(); ind.set_menu(menu)
def watch():
    for line in sys.stdin: pass
    GLib.idle_add(Gtk.main_quit)
threading.Thread(target=watch,daemon=True).start(); print('ready',flush=True); Gtk.main()
