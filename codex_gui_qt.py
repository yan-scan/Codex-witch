#!/usr/bin/env python3
import datetime, json, os, pathlib, re, sys, time, signal
from urllib.parse import urlsplit
from PySide6 import QtCore as C, QtGui as G, QtWidgets as W
H=pathlib.Path.home(); M=H/'.codex-switch'; HERE=pathlib.Path(__file__).resolve().parent
MODES={'openai':'官方 ChatGPT','OpenAI':'中转站 API'}
DEMO='--demo' in sys.argv

def redact(s):
    s=re.sub(r'https?://\S+','[链接已隐藏]',str(s)); return re.sub(r'(?i)\b(?:sk-[A-Za-z0-9*_-]+|eyJ[A-Za-z0-9_.-]+|Bearer\s+\S+)','[凭证已隐藏]',s)
def date(v):
    try:return datetime.datetime.fromtimestamp(float(v)).strftime('%Y-%m-%d %H:%M')
    except (ValueError,TypeError,OverflowError,OSError):return str(v or '—')
def eligible(r,target): return (not r.get('bound') or bool(r.get('forked_from_id'))) and not r.get('archived') and r.get('provider') in MODES and r['provider']!=target and target not in r.get('migrated_to',[])

def processes():
    out=[]
    for p in pathlib.Path('/proc').iterdir():
        if not p.name.isdigit():continue
        try:
            if p.stat().st_uid!=os.getuid():continue
            exe=os.readlink(p/'exe'); args=(p/'cmdline').read_bytes().split(b'\0'); name=pathlib.Path(exe).name.lower()
            if any(a.startswith(b'--type=') for a in args):continue
            if (exe.startswith('/usr/lib/chatgpt/') or name=='chatgpt') and name in ('chatgpt','electron'):out.append((int(p.name),'桌面客户端',exe))
            elif name=='code' and exe.startswith(('/usr/share/code/','/snap/code/','/usr/lib/code/')):out.append((int(p.name),'VS Code',exe))
        except OSError:pass
    return out

def format_thread_detail(data):
    messages=data.get('messages') or []
    if not messages:
        return '已读取会话历史文件，但当前历史范围内没有可显示的用户/助手文本消息。\\n\\n文件：' + str(data.get('path','')) + '\\n如果这是迁移分支，请检查原始会话文件是否仍在本机。'
    labels={'user':'用户','assistant':'助手','system':'系统'}
    out=[]
    for item in messages:
        role=labels.get(item.get('role'),item.get('role','消息'))
        out.append('【'+role+'】\n'+str(item.get('text','')).strip())
    suffix='\n\n（仅显示最近部分记录）' if data.get('truncated') else ''
    return '\n\n' + ('\n\n' + '—'*28 + '\n\n').join(out) + suffix

class Table(C.QAbstractTableModel):
    def __init__(self,headers,parent=None):super().__init__(parent);self.headers=headers;self.rows=[]
    def rowCount(self,parent=C.QModelIndex()):return 0 if parent.isValid() else len(self.rows)
    def columnCount(self,parent=C.QModelIndex()):return 0 if parent.isValid() else len(self.headers)
    def headerData(self,i,orientation,role=C.Qt.DisplayRole):
        if role==C.Qt.DisplayRole and orientation==C.Qt.Horizontal:return self.headers[i]
    def data(self,index,role=C.Qt.DisplayRole):
        if not index.isValid():return None
        r=self.rows[index.row()]
        if role==C.Qt.DisplayRole:return r['cells'][index.column()]
        if role==C.Qt.ToolTipRole:return r.get('title',r.get('name','')) if index.column()==0 else r['cells'][index.column()]
        if role==C.Qt.UserRole:return r
    def replace(self,rows):
        if rows==self.rows:return
        self.beginResetModel();self.rows=rows;self.endResetModel()

class Filter(C.QSortFilterProxyModel):
    def __init__(self,parent=None):super().__init__(parent);self.query='';self.provider='全部';self.state='全部'
    def filterAcceptsRow(self,row,parent):
        r=self.sourceModel().rows[row]
        return (not self.query or self.query in (r.get('title','')+' '+r.get('id','')).casefold()) and (self.provider=='全部' or r.get('provider')==self.provider) and (self.state=='全部' or r['cells'][3]==self.state)

class App(W.QMainWindow):
    def __init__(self):
        super().__init__();self.setWindowTitle('Codex Switch · 会话切换助手');self.setWindowIcon(G.QIcon(str(HERE/'icon.png')));self.resize(1120,800);self.setMinimumSize(820,580)
        self.settings=C.QSettings('CodexSwitch','Qt3') if not DEMO else None;self.info={};self.backups=[];self.dirty=True;self.busy=False;self.error='';self.url=None;self.pending=None;self.closed=[];self.mutations=[];self.tray=None;self.buffer=b'';self.action='';self.start=0
        root=W.QWidget();self.setCentralWidget(root);outer=W.QVBoxLayout(root);outer.setContentsMargins(14,12,14,10);outer.setSpacing(10)
        head=W.QHBoxLayout();logo=W.QLabel();logo.setPixmap(self.windowIcon().pixmap(42,42));head.addWidget(logo);brand=W.QVBoxLayout();brand.addWidget(self.label('Codex Switch','brand'));brand.addWidget(self.label('会话切换助手 / V3.0 · Qt','muted'));head.addLayout(brand);head.addStretch();self.badge=self.label('正在检查','badge');head.addWidget(self.badge);outer.addLayout(head)
        body=W.QHBoxLayout();outer.addLayout(body,1);nav=W.QFrame();nav.setObjectName('card');nav.setFixedWidth(174);nl=W.QVBoxLayout(nav);nl.setContentsMargins(8,10,8,10);self.nav=W.QButtonGroup(self);self.nav.setExclusive(True)
        self.pages=W.QStackedWidget();body.addWidget(nav);body.addWidget(self.pages,1)
        for i,title in enumerate(['⌂  总览','▤  会话管理','▣  备份与恢复','⚙  设置与帮助']):
            b=W.QPushButton(title);b.setCheckable(True);b.setObjectName('nav');self.nav.addButton(b,i);nl.addWidget(b)
        nl.addStretch();nl.addWidget(self.label('● 本地运行','muted'));self.nav.buttonClicked.connect(lambda b:self.show_page(self.nav.id(b)))
        self.home();self.sessions();self.backup_page();self.settings_page();self.nav.button(0).setChecked(True)
        foot=W.QHBoxLayout();self.stage=self.label('准备就绪','muted');foot.addWidget(self.stage,1);self.elapsed=self.label('','muted');foot.addWidget(self.elapsed);self.login=self.button('打开登录网页',self.open_login);self.login.setEnabled(False);foot.addWidget(self.login);outer.addLayout(foot);self.progress=W.QProgressBar();self.progress.setTextVisible(False);self.progress.setFixedHeight(7);outer.addWidget(self.progress)
        self.proc=C.QProcess(self);self.proc.setProcessChannelMode(C.QProcess.MergedChannels);self.proc.readyReadStandardOutput.connect(self.read);self.proc.finished.connect(self.finish);self.proc.errorOccurred.connect(self.proc_error)
        self.theme();self.scale_font();
        if self.settings:
            g=self.settings.value('geometry');sizes=self.settings.value('splitter');
            if g:self.restoreGeometry(g)
            if sizes:self.split.restoreState(sizes)
        if DEMO:self.mock()
        else:C.QTimer.singleShot(0,lambda:self.run('status'))
    def label(self,text='',kind=''):w=W.QLabel(text);w.setObjectName(kind);return w
    def button(self,text,fn,mut=False):
        b=W.QPushButton(text);b.clicked.connect(fn);b.setToolTip(text)
        if mut:self.mutations.append(b)
        return b
    def card(self,layout):
        f=W.QFrame();f.setObjectName('card');v=W.QVBoxLayout(f);v.setContentsMargins(14,12,14,12);v.setSpacing(8);layout.addWidget(f);return v
    def page(self,title=None,desc=None):
        p=W.QWidget();v=W.QVBoxLayout(p);v.setContentsMargins(0,0,0,0);v.setSpacing(10);self.pages.addWidget(p)
        if title:v.addWidget(self.label(title,'section'))
        if desc:
            d=self.label(desc,'muted');d.setWordWrap(True);v.addWidget(d)
        return v
    def row(self,layout,*widgets):
        h=W.QHBoxLayout();h.setSpacing(8);layout.addLayout(h)
        for w in widgets:h.addWidget(w)
        return h
    def home(self):
        v=self.page();self.split=W.QSplitter(C.Qt.Vertical);self.split.setChildrenCollapsible(False);v.addWidget(self.split,1)
        upper=W.QWidget();u=W.QVBoxLayout(upper);u.setContentsMargins(0,0,0,0);c=self.card(u);c.addWidget(self.label('当前环境','muted'));self.mode=self.label('正在读取','mode');c.addWidget(self.mode);self.detail=self.label('','muted');self.detail.setWordWrap(True);c.addWidget(self.detail)
        h=W.QHBoxLayout();c.addLayout(h);self.metrics=[]
        for name in ['全部会话','官方会话','中转会话','账号绑定']:
            f=W.QFrame();f.setObjectName('metric');l=W.QVBoxLayout(f);l.setContentsMargins(12,6,12,6);l.addWidget(self.label(name,'muted'));n=self.label('—','number');l.addWidget(n);self.metrics.append(n);h.addWidget(f,1)
        self.official=self.button('切换到官方 ChatGPT',lambda:self.switch('official'),True);self.relay=self.button('切换到中转站 API',lambda:self.switch('relay'),True);self.row(c,self.official,self.relay)
        self.row(c,self.button('刷新状态',lambda:self.run('status'),True),self.button('健康检查',lambda:self.run('doctor'),True),self.button('迁移全部',lambda:self.sync(None),True),self.button('立即备份',lambda:self.run('backup'),True),self.button('恢复备份',lambda:self.show_page(2)))
        warn=self.label('切换前保存任务并退出客户端。迁移会为会话创建新分支和新 Session ID，原会话保留；仅处理未归档、未绑定的会话。中转站会收到复制的历史项目内容。','warn');warn.setWordWrap(True);c.addWidget(warn);self.split.addWidget(upper)
        lower=W.QWidget();l=W.QVBoxLayout(lower);l.setContentsMargins(0,0,0,0);c=self.card(l);h=W.QHBoxLayout();h.addWidget(self.label('操作日志','section'));h.addStretch();h.addWidget(self.button('清空',lambda:self.log.clear()));h.addWidget(self.button('导出日志',self.export));c.addLayout(h);self.log=W.QPlainTextEdit();self.log.setReadOnly(True);self.log.setMaximumBlockCount(3000);self.log.setObjectName('log');self.log.setMinimumHeight(90);c.addWidget(self.log,1);self.split.addWidget(lower);self.split.setStretchFactor(1,1)
    def view(self,model,widths):
        t=W.QTableView();t.setModel(model);t.setWordWrap(False);t.setTextElideMode(C.Qt.ElideRight);t.setAlternatingRowColors(True);t.setSelectionBehavior(W.QAbstractItemView.SelectRows);t.setSelectionMode(W.QAbstractItemView.ExtendedSelection);t.setEditTriggers(W.QAbstractItemView.NoEditTriggers);t.verticalHeader().hide();t.verticalHeader().setSectionResizeMode(W.QHeaderView.Fixed);t.verticalHeader().setDefaultSectionSize(38);h=t.horizontalHeader();h.setStretchLastSection(False);h.setSectionResizeMode(W.QHeaderView.Interactive);h.setSectionResizeMode(0,W.QHeaderView.Stretch)
        for i,w in enumerate(widths,1):t.setColumnWidth(i,w)
        return t
    def sessions(self):
        v=self.page('会话管理','查看、搜索和选择需要分支迁移的会话。迁移会生成新 Session ID，原会话保留；账号绑定和归档记录不可迁移。');self.search=W.QLineEdit();self.search.setPlaceholderText('搜索会话标题、Session ID');self.pfilter=W.QComboBox();self.pfilter.addItems(['全部','openai','OpenAI']);self.sfilter=W.QComboBox();self.sfilter.addItems(['全部','已匹配','待迁移','已分支','迁移副本','账号保护','已归档']);self.row(v,self.search,self.pfilter,self.sfilter,self.button('刷新',lambda:self.run('status'),True)).setStretch(0,1)
        self.sm=Table(['会话标题','Provider','模型','状态','更新时间'],self);self.proxy=Filter(self);self.proxy.setSourceModel(self.sm);self.st=self.view(self.proxy,[100,150,95,155]);v.addWidget(self.st,1);self.st.doubleClicked.connect(lambda _:self.details());self.st.selectionModel().selectionChanged.connect(self.selection)
        self.search.textChanged.connect(self.filter);self.pfilter.currentTextChanged.connect(self.filter);self.sfilter.currentTextChanged.connect(self.filter);self.sel=self.label('已选择 0 个会话','muted');self.row(v,self.sel,self.button('选择可迁移项',self.select_eligible),self.button('查看详情',self.details),self.button('迁移选中会话',self.sync_selected,True)).setStretch(0,1)
    def backup_page(self):
        v=self.page('备份与恢复','默认仅保留最新一份已验证的受管理备份。旧版备份可手动清理。');c=self.card(v);c.addWidget(self.label('最新有效备份 · 当前保留','section'));self.latest=self.label('尚未读取备份','mode');self.latest.setWordWrap(True);c.addWidget(self.latest);self.latest_detail=self.label('','muted');c.addWidget(self.latest_detail);self.row(c,self.button('立即备份',lambda:self.run('backup'),True),self.button('清理旧备份',self.prune,True),self.button('打开目录',lambda:self.open_dir(M/'backups')),self.button('刷新列表',lambda:self.run('backups'),True));v.addWidget(self.label('备份历史','section'));self.bm=Table(['备份名称','创建时间','大小','状态'],self);self.bt=self.view(self.bm,[165,100,120]);self.bt.setSelectionMode(W.QAbstractItemView.SingleSelection);v.addWidget(self.bt,1);self.row(v,self.label('恢复前另存当前数据，保留认证与配置。','warn'),self.button('恢复选中',self.restore,True)).setStretch(0,1)
    def pref(self,key,default=False):return self.settings.value(key,default,type=type(default)) if self.settings else default
    def settings_page(self):
        v=self.page('设置与帮助','调整显示、客户端管理和备份策略。');scroll=W.QScrollArea();scroll.setWidgetResizable(True);scroll.setFrameShape(W.QFrame.NoFrame);v.addWidget(scroll,1);w=W.QWidget();scroll.setWidget(w);grid=W.QGridLayout(w);grid.setContentsMargins(0,0,0,0);grid.setColumnStretch(0,1);grid.setColumnStretch(1,1)
        def panel(title,row,col):
            f=W.QFrame();f.setObjectName('card');l=W.QVBoxLayout(f);l.addWidget(self.label(title,'section'));grid.addWidget(f,row,col);return l
        a=panel('运行与安全',0,0)
        for text in ['✓ 切换前检查数据库占用','✓ 切换前自动创建备份','✓ 成功后保留最新一份备份','✓ 保护账号绑定及归档会话']:a.addWidget(self.label(text))
        a.addWidget(self.button('修复认证',self.repair,True));a.addStretch()
        b=panel('界面显示',0,1);self.dark=W.QCheckBox('深色主题');self.dark.setChecked(self.pref('dark'));b.addWidget(self.dark);self.dark.toggled.connect(self.theme);self.scale=W.QComboBox();self.scale.addItems(['80','90','100','110','125','150']);self.scale.setCurrentText(str(self.pref('scale',100)));self.row(b,self.label('字体缩放 (%)'),self.scale);self.scale.currentTextChanged.connect(self.scale_font);self.row(b,self.label('日志区域高度'),self.button('调整为 40%',lambda:self.split.setSizes([60,40])));b.addWidget(self.button('恢复默认布局',self.reset_layout));b.addStretch()
        a=panel('客户端与托盘',1,0);self.autoclose=W.QCheckBox('切换前请求客户端退出');self.autoclose.setChecked(self.pref('autoclose'));a.addWidget(self.autoclose);self.reopen=W.QCheckBox('切换后重启已退出的客户端');self.reopen.setChecked(self.pref('reopen'));a.addWidget(self.reopen);a.addWidget(self.button('请求安全退出客户端',self.close_clients,True));a.addWidget(self.button('启用系统托盘',self.enable_tray));self.hide_tray=W.QCheckBox('关闭窗口时隐藏到托盘');self.hide_tray.setChecked(self.pref('hide_tray'));a.addWidget(self.hide_tray)
        b=panel('数据与帮助',1,1);b.addWidget(self.label('保留策略：最新 1 份有效备份'));b.addWidget(self.button('清理旧备份',self.prune,True));b.addWidget(self.button('打开管理目录',lambda:self.open_dir(M)));b.addWidget(self.button('健康检查',lambda:self.run('doctor'),True));b.addWidget(self.button('关于与故障处理',lambda:W.QMessageBox.information(self,'关于 V3.0','Qt 图形界面，原 V2.4 后端。\n特定旧会话首次 HTTP 400 尚未根治。\n操作失败请保持客户端关闭，查看日志。\n托盘依赖桌面环境支持。')));grid.setRowStretch(2,1)
    def theme(self,*_):
        dark=self.dark.isChecked();bg,card,ink,muted,border,soft,green=('#121c26','#1d2b37','#e9f0f3','#a0b4c0','#344654','#25443e','#85e7c3') if dark else ('#f3f6f8','#ffffff','#172c3d','#647687','#dce5eb','#e0f5ea','#087b52')
        self.setStyleSheet(f'''QWidget {{background:{bg};color:{ink};}} QFrame#card {{background:{card};border:1px solid {border};border-radius:10px;}} QFrame#metric {{background:{bg};border:1px solid {border};border-radius:8px;}} QLabel {{background:transparent;}} QLabel#brand {{font-size:25px;font-weight:700;}} QLabel#section {{font-size:18px;font-weight:700;}} QLabel#mode {{font-size:23px;font-weight:700;color:{green};}} QLabel#number {{font-size:26px;font-weight:700;}} QLabel#muted {{color:{muted};}} QLabel#warn {{color:{'#e9b56d' if dark else '#92591b'};}} QLabel#badge {{background:{soft};color:{green};padding:7px 12px;border-radius:8px;}} QPushButton {{background:{card};border:1px solid {border};border-radius:7px;padding:7px 10px;min-height:18px;}} QPushButton:hover {{background:{soft};}} QPushButton:disabled {{color:{muted};}} QPushButton#nav {{text-align:left;border:0;padding:11px;}} QPushButton#nav:checked,QPushButton[current="true"] {{background:{soft};color:{green};font-weight:700;border:1px solid {green};}} QLineEdit,QComboBox {{background:{card};border:1px solid {border};border-radius:6px;padding:7px;}} QTableView {{background:{card};alternate-background-color:{bg};border:1px solid {border};gridline-color:{border};selection-background-color:{soft};selection-color:{ink};}} QHeaderView::section {{background:{soft};color:{ink};border:0;padding:8px;font-weight:600;}} QPlainTextEdit#log {{background:#182b39;color:#d5e8e8;border-radius:7px;padding:6px;}} QProgressBar {{background:{border};border:0;border-radius:3px;}} QProgressBar::chunk {{background:{green};border-radius:3px;}} QSplitter::handle {{background:{border};height:5px;}}''');self.update_buttons()
    def scale_font(self,*_):
        f=G.QFont('Noto Sans CJK SC');f.setPointSizeF(10*int(self.scale.currentText() or 100)/100);W.QApplication.instance().setFont(f)
        for t in (self.st,self.bt):t.verticalHeader().setDefaultSectionSize(max(36,G.QFontMetrics(f).height()+14))
    def reset_layout(self):self.scale.setCurrentText('100');self.dark.setChecked(False);self.resize(1120,800);self.split.setSizes([60,40])
    def show_page(self,i):
        self.pages.setCurrentIndex(i);self.nav.button(i).setChecked(True)
        if i==2 and self.dirty and not self.busy and not DEMO:self.run('backups')
    def append(self,s):self.log.appendPlainText(datetime.datetime.now().strftime('[%H:%M:%S] ')+redact(s))
    def export(self):
        p,_=W.QFileDialog.getSaveFileName(self,'导出日志','codex-switch.log','日志 (*.log)')
        if p:
            try:pathlib.Path(p).write_text(self.log.toPlainText(),encoding='utf-8')
            except OSError as e:W.QMessageBox.warning(self,'导出失败',str(e))
    def confirm(self,title,msg):return W.QMessageBox.question(self,title,msg,W.QMessageBox.Yes|W.QMessageBox.Cancel,W.QMessageBox.Cancel)==W.QMessageBox.Yes
    def update_buttons(self):
        for b in self.mutations:b.setEnabled(not self.busy)
        for b,key in [(self.official,'openai'),(self.relay,'OpenAI')]:
            active=self.info.get('healthy',False) and self.info.get('provider')==key;b.setProperty('current',active);b.setText(('当前：' if active else '切换到')+MODES[key]+(' ✓' if active else ''));b.setEnabled(not self.busy and not active);b.style().unpolish(b);b.style().polish(b)
    def filter(self,*_):self.proxy.query=self.search.text().casefold();self.proxy.provider=self.pfilter.currentText();self.proxy.state=self.sfilter.currentText();self.proxy.invalidateFilter();self.selection()
    def selected(self):return [self.proxy.data(i,C.Qt.UserRole) for i in self.st.selectionModel().selectedRows()]
    def selection(self,*_):
        if hasattr(self,'sel'):self.sel.setText(f'已选择 {len(self.selected())} / {self.proxy.rowCount()} 个会话')
    def select_eligible(self):
        s=self.st.selectionModel();s.clearSelection();target=self.info.get('provider');selection=C.QItemSelection()
        for i in range(self.proxy.rowCount()):
            ix=self.proxy.index(i,0)
            if eligible(self.proxy.data(ix,C.Qt.UserRole),target):selection.select(ix,self.proxy.index(i,self.proxy.columnCount()-1))
        s.select(selection,C.QItemSelectionModel.Select|C.QItemSelectionModel.Rows)
    def details(self):
        rows=self.selected()
        if not rows: return
        r=rows[0]
        d=W.QDialog(self);d.setWindowTitle('会话详情');d.resize(900,680)
        l=W.QVBoxLayout(d)
        origin=f"\n分支自：{r['forked_from_id']}" if r.get('forked_from_id') else ''
        head=W.QLabel(f"{r['title']}\nSession ID: {r['id']}  ·  Provider: {r['provider']}  ·  模型: {r.get('model','')}{origin}")
        head.setWordWrap(True);l.addWidget(head)
        self.detail_text=W.QPlainTextEdit();self.detail_text.setReadOnly(True)
        self.detail_text.setPlainText('正在读取本地聊天历史……')
        l.addWidget(self.detail_text,1)
        l.addWidget(self.button('关闭',d.accept))
        self.detail_dialog=d;d.setModal(False);d.show()
        self.run('thread-detail',ids=[r['id']])
    def update_status(self,v):
        self.info=v;target=v.get('provider');rs=v.get('threads',[]);self.mode.setText(MODES.get(target,'未知环境'));self.detail.setText(f"Provider  {target}  ·  {v.get('version','')}  ·  磁盘剩余 {v.get('free',0)/1024**3:.0f} GB");self.badge.setText('✓ 环境正常' if v.get('healthy') else '！需要检查');self.badge.setStyleSheet('' if v.get('healthy') else 'background:#fff0d2;color:#8b561b;padding:7px;border-radius:8px;')
        for w,n in zip(self.metrics,[len(rs),sum(r['provider']=='openai' for r in rs),sum(r['provider']=='OpenAI' for r in rs),sum(r['bound'] for r in rs)]):w.setText(str(n))
        rows=[]
        for r in rs:
            st='已归档' if r['archived'] else '已分支' if target in r.get('migrated_to',[]) else '迁移副本' if r.get('forked_from_id') else '账号保护' if r['bound'] else '已匹配' if r['provider']==target else '待迁移' if eligible(r,target) else '未知';rows.append(dict(r,cells=[' '.join(r['title'].split()),r['provider'],r.get('model',''),st,date(r.get('updated_at'))]))
        self.sm.replace(rows);self.selection();self.update_buttons();self.append('认证与数据库正常' if v.get('healthy') else v.get('error','状态异常'));
        if v.get('pending_migrations'):self.append(f"警告：{v['pending_migrations']} 个分支迁移记录待核对，程序已跳过以防止重复创建")
    def render_backups(self,items):
        self.backups=items;self.dirty=False;valid=sorted((r for r in items if r['managed']),key=lambda r:r['mtime'],reverse=True);latest=valid[0] if valid else None;self.latest.setText(latest['name'] if latest else '暂无已验证备份');self.latest_detail.setText(f"{date(latest['mtime'])}  ·  {latest['size']/1024**3:.2f} GB" if latest else '请先创建备份');self.bm.replace([dict(r,cells=[r['name'],date(r['mtime']),f"{r['size']/1024**3:.2f} GB",'当前保留' if r==latest else '旧备份' if r['managed'] else '旧版/未验证']) for r in items])
    def sync_selected(self):
        rows=self.selected()
        if not rows or not all(eligible(r,self.info.get('provider')) for r in rows):W.QMessageBox.warning(self,'无法迁移','请选择未归档、未迁移的会话。原始账号绑定会话仍受保护；由本程序创建的迁移副本可以反向迁移。');return
        self.sync([r['id'] for r in rows])
    def sync(self,ids):
        if self.confirm('分支迁移会话','将完整历史复制到当前 Provider，并生成新的 Session ID；原会话保持不变。操作前自动备份。请保存并关闭所有 Codex 客户端。中转站将接收被复制的历史内容。') :self.run('sync',ids=ids)
    def prune(self):
        if self.confirm('清理旧备份','永久删除受管理的旧备份和已识别旧版备份，仅保留最新有效备份。未知目录和独立备份不会删除。'):self.run('prune',legacy=True)
    def restore(self):
        rows=self.bt.selectionModel().selectedRows()
        if not rows:return
        r=self.bm.data(rows[0],C.Qt.UserRole)
        if not r['managed']:W.QMessageBox.warning(self,'无法恢复','请选择已验证的 V2 备份。');return
        if self.confirm('恢复历史','恢复会替换当前历史，备份后新增聊天不会出现在恢复后的目录。原目录另存，认证与配置保留。恢复后如需跨 Provider 使用，请执行分支迁移再打开客户端。'):self.run('restore',name=r['name'])
    def switch(self,mode,repair=False):
        if self.busy:return
        if not repair and self.info.get('healthy') and self.info.get('provider')==('openai' if mode=='official' else 'OpenAI'):self.stage.setText('已处于目标模式');return
        if DEMO:self.append('演示模式：不操作真实数据');return
        self.show_page(0);self.pending=(mode,repair)
        if self.autoclose.isChecked() and processes():
            if not self.close_clients():self.pending=None;return
            self.stage.setText('等待客户端退出，请再次点击切换');self.pending=None;return
        if repair:self.confirm_switch(mode,True,None)
        else:self.run('preview-'+mode)
    def confirm_switch(self,mode,repair,preview):
        target='openai' if mode=='official' else 'OpenAI';n=preview.get('count',0) if preview else sum(eligible(r,target) for r in self.info.get('threads',[]));msg=f'切换至 {MODES[target]}，预计创建 {n} 个新会话分支（会生成新 Session ID），原会话保持不变。自动备份并保护账号绑定会话。\n请确认任务已保存、客户端已退出。'
        if mode=='relay':msg+='\n中转站续聊可能向第三方发送官方阶段的项目历史。'
        else:msg+='\n请在浏览器完成官方账号登录。'
        if repair:msg+='\n将重置认证并重新验证。'
        if self.confirm('确认切换',msg):self.run(mode,repair=repair)
    def repair(self):
        mode,ok=W.QInputDialog.getItem(self,'修复认证','选择目标模式',['官方 ChatGPT','中转站 API'],0,False)
        if ok:self.switch('official' if mode=='官方 ChatGPT' else 'relay',True)
    def run(self,cmd,ids=None,repair=False,name=None,legacy=False):
        if self.busy:return
        if DEMO:self.append('演示模式：不执行 '+cmd);return
        if cmd not in ('status','doctor','backups','thread-detail') and processes():W.QMessageBox.warning(self,'客户端仍在运行','请先保存任务并退出桌面端、VS Code 与 CLI。');return
        self.busy=True;self.action=cmd;self.error='';self.preview=None;self.url=None;self.buffer=b'';self.start=time.monotonic();self.login.setEnabled(False);self.stage.setText('正在执行：'+cmd);self.append(self.stage.text());self.progress.setRange(0,0);self.update_buttons()
        args=['-u',str(HERE/'manager_v2.py'),cmd]
        if ids is not None:args+=['--ids-json',json.dumps(ids)]
        if repair:args+=['--repair']
        if name:args+=['--name',name]
        if legacy:args+=['--legacy','--keep','1']
        if cmd in ('official','relay','sync','backup'):args+=['--auto-keep','1']
        env=C.QProcessEnvironment.systemEnvironment();env.remove('CSM_BACKEND_PYTHON');self.proc.setProcessEnvironment(env);self.proc.setStandardInputFile(C.QProcess.nullDevice());self.proc.start(os.environ.get('CSM_BACKEND_PYTHON',sys.executable),args)
    def read(self):
        self.buffer+=bytes(self.proc.readAllStandardOutput());lines=self.buffer.split(b'\n');self.buffer=lines.pop()
        for raw in lines:self.line(raw.decode('utf-8','replace').strip())
    def line(self,line):
        try:v=json.loads(line)
        except ValueError:v=None
        if isinstance(v,dict) and 'event' in v:
            k=v['event']
            if k=='status':self.update_status(v)
            elif k=='backups':self.render_backups(v['items'])
            elif k=='thread_detail':
                if getattr(self,'detail_text',None) and self.detail_text: self.detail_text.setPlainText(format_thread_detail(v))
            elif k=='preview':
                self.preview=v;self.append(f"前置检查通过：预计创建 {v['count']} 个新分支")
                if v.get('pending'):self.append(f"注意：有 {v['pending']} 个迁移记录待核对，已跳过以避免重复创建")
            elif k=='progress':self.progress.setRange(0,max(1,v['total']));self.progress.setValue(v['done']);self.stage.setText(f"创建会话分支 {v['done']} / {v['total']}");self.append(self.stage.text())
            elif k=='migration':self.append(f"分支完成：{v.get('source_id','')} → {v.get('target_id','')}（{v.get('source_provider','')} → {v.get('target_provider','')}）")
            elif k=='backup':self.append('备份完成：'+v['path'])
            elif k in ('note','error'):
                msg=redact(v['message']);self.stage.setText(msg);self.append(('错误：' if k=='error' else '')+msg)
                if k=='error':self.error=msg
        else:
            for url in re.findall(r'https://\S+',line):
                u=urlsplit(url)
                if u.hostname=='auth.openai.com' and u.path=='/oauth/authorize':self.url=url;self.login.setEnabled(True);self.stage.setText('等待浏览器登录')
            if line:self.append(line)
    def proc_error(self,e):
        if e==C.QProcess.FailedToStart:self.error='后台 Python 或程序无法启动';self.finish(1,C.QProcess.NormalExit)
    def finish(self,rc,status):
        self.read()
        if self.buffer:self.line(self.buffer.decode('utf-8','replace'));self.buffer=b''
        cmd=self.action;self.busy=False;self.url=None;self.login.setEnabled(False);self.progress.setRange(0,100);self.progress.setValue(100 if rc==0 else 0);self.elapsed.setText(f'耗时 {time.monotonic()-self.start:.1f} s');self.stage.setText(('检查完成：需要处理异常' if cmd in ('status','doctor') and not self.info.get('healthy') else '操作完成') if rc==0 else '操作停止，请查看日志');self.update_buttons()
        if cmd in ('official','relay','backup','sync','restore','prune'):self.dirty=True
        if rc!=0:
            if cmd not in ('status','doctor','backups','preview-official','preview-relay','prune'):self.info['healthy']=False;self.badge.setText('！需要检查');self.update_buttons()
            W.QMessageBox.warning(self,'操作未完成',(self.error or '后台执行失败')+'\n请保持客户端关闭，检查日志；不要自行修改数据库。')
            if cmd in ('official','relay','sync'): C.QTimer.singleShot(300,lambda:self.run('status'))
            return
        if cmd.startswith('preview-') and self.preview:self.confirm_switch(cmd.split('-',1)[1],False,self.preview);return
        if cmd in ('official','relay') and self.reopen.isChecked():
            for _,_,exe in self.closed:C.QProcess.startDetached(exe,[])
            self.closed=[]
        if self.pages.currentIndex()==2 and self.dirty and cmd!='backups':C.QTimer.singleShot(0,lambda:self.run('backups'))
    def open_login(self):
        if self.url:G.QDesktopServices.openUrl(C.QUrl(self.url))
    def open_dir(self,p):
        if not DEMO:G.QDesktopServices.openUrl(C.QUrl.fromLocalFile(str(p)))
    def close_clients(self):
        if DEMO:return False
        apps=processes()
        if not apps:W.QMessageBox.information(self,'客户端','未发现已识别主进程，仍需确认 CLI 已退出。');return True
        if not self.confirm('请求退出','请先保存文件及任务。将发送 SIGTERM，不使用 SIGKILL。\n'+'\n'.join(f'{name} PID {pid}' for pid,name,_ in apps)):return False
        self.closed=[]
        for item in apps:
            if item in processes():
                try:os.kill(item[0],signal.SIGTERM);self.closed.append(item)
                except OSError:pass
        self.stage.setText('已请求退出，请确认后再次点击切换');return True
    def enable_tray(self):
        if not W.QSystemTrayIcon.isSystemTrayAvailable():W.QMessageBox.warning(self,'托盘不可用','当前桌面未提供 Qt 系统托盘，请保持窗口打开。');return
        if self.tray:return
        self.tray=W.QSystemTrayIcon(self.windowIcon(),self);menu=W.QMenu(self)
        for title,fn in [('打开窗口',self.showNormal),('切换官方',lambda:self.tray_switch('official')),('切换中转站',lambda:self.tray_switch('relay')),('刷新状态',lambda:self.run('status')),('退出',self.quit_tray)]:menu.addAction(title,fn)
        self.tray.setContextMenu(menu);self.tray.activated.connect(lambda reason:self.showNormal() if reason==W.QSystemTrayIcon.Trigger else None);self.tray.show()
    def tray_switch(self,mode):self.showNormal();self.raise_();self.switch(mode)
    def quit_tray(self):
        if not self.busy:self.hide_tray.setChecked(False);self.close()
    def closeEvent(self,e):
        if self.busy:W.QMessageBox.warning(self,'任务进行中','请等待操作完成。');e.ignore();return
        if self.tray and self.tray.isVisible() and self.hide_tray.isChecked():
            if self.confirm('隐藏窗口','请确认托盘图标可见。是否隐藏到托盘？'):self.hide();e.ignore();return
        if self.settings:
            for k,v in [('geometry',self.saveGeometry()),('splitter',self.split.saveState()),('dark',self.dark.isChecked()),('scale',int(self.scale.currentText())),('autoclose',self.autoclose.isChecked()),('reopen',self.reopen.isChecked()),('hide_tray',self.hide_tray.isChecked())]:self.settings.setValue(k,v)
        e.accept()
    def mock(self):
        rows=[dict(id=str(i),title='在 Ubuntu 系统下安装 Snipaste 工具' if i==1 else '项目会话 '+str(i)+'\n'+('超长标题 '*100 if i==2 else ''),provider='openai',model='gpt-6.2-sol',archived=False,bound=i==0,updated_at=1796000000-i*3600) for i in range(19)];self.update_status(dict(provider='openai',threads=rows,healthy=True,version='codex-cli 0.177.4',free=648*1024**3));self.render_backups([dict(name='v2_manual_20261130_101351_042357',managed=True,mtime=1796000000,size=1825361100)]);self.append('演示模式：不连接真实 Codex')

if __name__=='__main__':
    app=W.QApplication(sys.argv);app.setStyle('Fusion');win=App();win.show();sys.exit(app.exec())
