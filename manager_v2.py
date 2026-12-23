#!/usr/bin/env python3
"""GUI backend. Uses the tested native RPC functions; no direct history writes."""
import argparse, datetime, fcntl, json, os, pathlib, shutil, sqlite3, subprocess, sys, tempfile, tomllib, uuid
import codex_sync as s
H=s.HOME; R=s.ROOT; M=H/'.codex-switch'; P=M/'profiles'; B=M/'backups'
TARGET={'official':'openai','relay':'OpenAI'}
MARK='.switch-manager-v2.json'
MIGRATIONS=M/'fork-migrations.json'
def emit(kind, **data): print(json.dumps(dict(event=kind,**data),ensure_ascii=False),flush=True)
def note(msg): emit('note',message=msg)
def atomic(path, data):
    fd,n=tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as f: f.write(data); f.flush(); os.fsync(f.fileno())
        os.replace(n,path)
    finally:
        if os.path.exists(n): os.unlink(n)
def config(path): return tomllib.loads(path.read_text())
def validate(mode, raw):
    c=tomllib.loads(raw.decode()); p=c.get('model_provider','openai')
    if mode=='official':
        if p!='openai' or b'a8pi.com' in raw.lower() or c.get('model_providers') or c.get('openai_base_url') or c.get('chatgpt_base_url'): raise RuntimeError('官方配置存在第三方路由或 Provider 错误')
    elif p!='OpenAI' or c.get('model_providers',{}).get('OpenAI',{}).get('base_url','').rstrip('/')!='https://www.a8pi.com/v1': raise RuntimeError('中转站配置与已验证地址不匹配')
def keycheck(raw):
    a=json.loads(raw)
    if a.get('auth_mode')!='apikey' or not a.get('OPENAI_API_KEY') or a.get('tokens'): raise RuntimeError('中转站认证文件不合法')
def check_db(path):
    if not path.is_file(): raise RuntimeError('缺少数据库 '+path.name)
    with __import__("contextlib").closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=5)) as c:
        if c.execute('PRAGMA quick_check').fetchall()!=[('ok',)]: raise RuntimeError('数据库检查失败 '+path.name)
def both(root=R):
    for n in ('state_5.sqlite','thread_history_1.sqlite'): check_db(root/n)
def mode_now(): return config(R/'config.toml').get('model_provider','openai')
def load_migrations():
    if not MIGRATIONS.exists():
        return []
    if MIGRATIONS.is_symlink() or not MIGRATIONS.is_file():
        raise RuntimeError('迁移映射文件异常，拒绝继续')
    try:
        data=json.loads(MIGRATIONS.read_text(encoding='utf-8'))
    except (OSError, ValueError) as e:
        raise RuntimeError('无法读取迁移映射：'+str(e))
    if not isinstance(data,dict) or data.get('version')!=1 or not isinstance(data.get('migrations'),list):
        raise RuntimeError('迁移映射格式不受支持')
    result=[]
    for item in data['migrations']:
        if not isinstance(item,dict): continue
        if item.get('status') not in ('pending','complete'): continue
        if not all(isinstance(item.get(k),str) and item.get(k) for k in ('source_id','source_provider','target_provider')): continue
        if item.get('target_id') is not None and not isinstance(item.get('target_id'),str): continue
        result.append(item)
    return result

def save_migrations(items):
    M.mkdir(parents=True,exist_ok=True)
    atomic(MIGRATIONS,json.dumps({'version':1,'migrations':items},ensure_ascii=False,indent=2).encode('utf-8'))

def migration_indexes(thread_rows=None):
    thread_rows = s.rows() if thread_rows is None else thread_rows
    migrated_to={}; forked_from={}; pending=[]
    for item in load_migrations():
        source=item['source_id']; target=item['target_provider']; target_id=item.get('target_id')
        if item['status']=='pending':
            pending.append(item)
        elif target_id in thread_rows and thread_rows[target_id][0]==target:
            migrated_to.setdefault(source,set()).add(target)
            forked_from[target_id]=source
    return migrated_to,forked_from,pending

def list_threads():
    with __import__("contextlib").closing(sqlite3.connect(s.DB.as_uri()+'?mode=ro',uri=True,timeout=5)) as c:
        cols={r[1] for r in c.execute('PRAGMA table_info(threads)')}
        date='COALESCE(updated_at_ms/1000.0,updated_at)' if {'updated_at_ms','updated_at'}<=cols else ('updated_at' if 'updated_at' in cols else 'NULL')
        sql='SELECT id,title,model_provider,model,archived,creator_user_id,creator_account_id,'+date+' AS last_update FROM threads ORDER BY last_update DESC,id'
        raw=list(c.execute(sql))
    thread_rows=s.rows(); migrated_to,forked_from,_=migration_indexes(thread_rows)
    return [dict(id=i,title=t or i,provider=p,model=m or '',archived=bool(a),bound=bool(u or ac),updated_at=dt,
                 migrated_to=sorted(migrated_to.get(i,set())),forked_from_id=forked_from.get(i))
            for i,t,p,m,a,u,ac,dt in raw]

def status():
    mode=mode_now(); threads=list_threads(); err=None
    try: s.preflight(); both()
    except Exception as e: err=str(e)
    _,_,pending=migration_indexes(s.rows())
    emit('status',provider=mode,threads=threads,healthy=err is None,error=err or '',version=s.cli_version(),free=shutil.disk_usage(H).free,pending_migrations=len(pending))
def pre_mutation():
    note('检查数据库占用与运行环境'); s.check_closed()
    if pathlib.Path(os.environ.get('CODEX_HOME',str(R))).resolve()!=R.resolve(): raise RuntimeError('CODEX_HOME 不匹配')
    s.check_cli_version()
    if any(('OPENAI' in k.upper() or 'CODEX' in k.upper()) and k!='CODEX_HOME' for k in os.environ): raise RuntimeError('存在 OpenAI/Codex 环境覆盖变量')
    both(); s.check_closed()
def stamp(): return datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f')
def require_space(source, destination):
    size=0
    for base,dirs,files in os.walk(source,followlinks=False):
        for name in files:
            p=pathlib.Path(base)/name
            if not p.is_symlink(): size+=p.lstat().st_size
    if shutil.disk_usage(destination).free < size+512*1024**2: raise RuntimeError('可用空间不足，至少需备份大小加 512 MiB')
def backup(reason):
    pre_mutation(); B.mkdir(parents=True,exist_ok=True)
    require_space(R,B)
    dest=B/('v2_'+reason+'_'+stamp()); note('正在创建完整备份（跳过运行时 Socket）')
    s.backup_tree(R,dest); both(dest)
    # Marker denotes completed and checked backup, not a guarantee of full semantic integrity.
    atomic(dest/MARK,json.dumps({'format':2,'reason':reason,'created':datetime.datetime.now().isoformat()}).encode())
    emit('backup',path=str(dest)); return dest
def candidates(target):
    other='OpenAI' if target=='openai' else 'openai'
    thread_rows=s.rows(); migrated_to,forked_from,pending=migration_indexes(thread_rows)
    blocked={item['source_id'] for item in pending if item['target_provider']==target}
    # A thread created by this manager's verified fork is allowed to move back
    # across providers even if ChatGPT assigned creator/account IDs to it.
    # Original account-bound threads remain protected.
    managed_children=set(forked_from)
    return {i for i,(p,m,a,u,ac) in thread_rows.items()
            if p==other and a==0 and (not (u or ac) or i in managed_children)
            and target not in migrated_to.get(i,set()) and i not in blocked}

def selected(target, ids):
    eligible=candidates(target)
    if ids is None: return sorted(eligible)
    if not set(ids)<=eligible: raise RuntimeError('选择的会话已变化、已分支或不符合条件，请刷新后重试')
    return sorted(set(ids))

def sync(target, ids):
    if s.preflight()!=target: raise RuntimeError('认证与目标 Provider 不一致')
    todo=selected(target,ids); before=s.rows(); emit('progress',done=0,total=len(todo))
    for n,source_id in enumerate(todo,1):
        s.check_closed(); now=s.rows()
        if now.keys()!=before.keys() or now.get(source_id)!=before.get(source_id):
            raise RuntimeError('会话状态发生变化，停止迁移')
        source_provider=now[source_id][0]
        pending=load_migrations()
        pending.append({'status':'pending','source_id':source_id,'source_provider':source_provider,
                        'target_provider':target,'target_id':None,'created_at':datetime.datetime.now().isoformat()})
        save_migrations(pending)
        note('正在分支会话：'+source_id)
        new_id=s.fork_thread(source_id,target)
        after=s.rows()
        if new_id not in after or after[new_id][0]!=target:
            raise RuntimeError('fork 后数据库未记录目标会话或 Provider 不匹配')
        if source_id not in after or after[source_id]!=now[source_id]:
            raise RuntimeError('原会话发生变化；拒绝接受迁移结果')
        added=set(after)-set(now)
        if added!={new_id}:
            raise RuntimeError('fork 产生了非预期数据库变化：'+', '.join(sorted(added)[:8]))
        if any(after[k]!=now[k] for k in now if k!=source_id):
            raise RuntimeError('fork 意外修改了其他会话')
        archived, creator_user_id, creator_account_id = after[new_id][2:5]
        if archived:
            raise RuntimeError('新分支意外处于归档状态，拒绝登记迁移')
        # Official ChatGPT may legitimately stamp a newly forked thread with
        # creator_user_id / creator_account_id. This is expected ownership of
        # the new child, not an original protected thread. Relay API-key threads
        # must remain unbound. Provenance is recorded in fork-migrations.json
        # and is the only exception that makes such a child eligible later.
        if target == 'OpenAI' and (creator_user_id or creator_account_id):
            raise RuntimeError('中转站 API 新分支意外绑定了 ChatGPT 账号，拒绝迁移')
        records=load_migrations()
        for item in reversed(records):
            if item['status']=='pending' and item['source_id']==source_id and item['target_provider']==target:
                item['status']='complete'; item['target_id']=new_id
                item['completed_at']=datetime.datetime.now().isoformat()
                break
        else:
            raise RuntimeError('迁移映射写入丢失')
        save_migrations(records)
        emit('migration',source_id=source_id,target_id=new_id,source_provider=source_provider,target_provider=target)
        if n==1 and len(todo)>1:
            note('首个会话分支及历史校验通过，继续处理剩余会话')
        emit('progress',done=n,total=len(todo),id=source_id,target_id=new_id)
        before=after
    note(f'分支迁移完成：{len(todo)} 个；原会话及原 Session ID 均保留，未调用 turn/start')


def manifest_snapshot():
    return MIGRATIONS.read_bytes() if MIGRATIONS.exists() else None

def restore_manifest_snapshot(raw):
    if raw is None:
        MIGRATIONS.unlink(missing_ok=True)
    else:
        atomic(MIGRATIONS,raw)

def restore_codex_snapshot(snapshot):
    """Atomically replace ~/.codex with the pre-operation verified snapshot."""
    s.check_closed()
    staging=H/('.codex-rollback-stage-'+uuid.uuid4().hex)
    displaced=H/('.codex-failed-operation-'+stamp())
    try:
        shutil.copytree(snapshot,staging,symlinks=True)
        (staging/MARK).unlink(missing_ok=True)
        both(staging)
        s.check_closed()
        R.rename(displaced)
        try:
            staging.rename(R)
        except BaseException:
            displaced.rename(R)
            raise
        both()
        try: shutil.rmtree(displaced)
        except OSError: note('回滚成功，但临时失败目录仍保留：'+str(displaced))
    finally:
        if staging.exists(): shutil.rmtree(staging,ignore_errors=True)

def rollback_operation(snapshot, manifest_before, cause):
    note('操作失败，正在从操作前备份回滚配置、认证和会话数据')
    try:
        restore_codex_snapshot(snapshot)
        restore_manifest_snapshot(manifest_before)
        restored=s.preflight()
        note('自动回滚完成；已恢复原 Provider：'+restored+'。原始会话数据已还原。')
    except Exception as rollback_error:
        raise RuntimeError(f'{cause}；自动回滚未能完成：{rollback_error}。请保持客户端关闭，备份位于 {snapshot}') from cause

def preview(mode):
    pre_mutation(); s.preflight(); target=TARGET[mode]
    validate(mode,(P/mode/'config.toml').read_bytes())
    if mode=='relay': keycheck((P/'relay/auth.json').read_bytes())
    B.mkdir(parents=True,exist_ok=True); require_space(R,B)
    emit('preview',mode=mode,count=len(candidates(target)),protected=sum(t['bound'] for t in list_threads()),pending=sum(1 for x in load_migrations() if x['status']=='pending' and x['target_provider']==target))

def switch(mode, ids, repair=False):
    target=TARGET[mode]; pre_mutation(); raw=(P/mode/'config.toml').read_bytes(); validate(mode,raw)
    key=None
    if mode=='relay': key=(P/'relay/auth.json').read_bytes(); keycheck(key)
    current=None
    try: current=s.preflight()
    except Exception:
        if not repair: raise RuntimeError('当前认证与配置不一致。请使用“修复认证”并选择目标模式。')
    todo=selected(target,ids)
    if current==target and not repair and not todo:
        note('已处于目标模式，没有尚未分支的会话'); return
    snapshot=backup('switch'); manifest_before=manifest_snapshot()
    try:
        s.check_closed()
        if current:
            old='official' if current=='openai' else 'relay'; oldraw=(R/'config.toml').read_bytes(); validate(old,oldraw)
            atomic(P/old/'config.toml',oldraw)
            if old=='relay':
                oldkey=(R/'auth.json').read_bytes(); keycheck(oldkey); atomic(P/old/'auth.json',oldkey)
        if current!=target or repair:
            s.check_closed()
            if mode=='official':
                note('正在切换官方认证；原认证已由完整备份保护')
                subprocess.run([s.CLI,'logout'],check=True,stdin=subprocess.DEVNULL)
                atomic(R/'config.toml',raw)
                note('请在浏览器完成官方账号登录')
                subprocess.run([s.CLI,'login'],check=True,stdin=subprocess.DEVNULL)
            else:
                # API-key auth is file-backed. Replace it atomically; logging out
                # first would create an unnecessary credential-loss window.
                atomic(R/'auth.json',key); atomic(R/'config.toml',raw)
        if s.preflight()!=target: raise RuntimeError('目标认证验证失败，未开始会话分支')
        sync(target,ids)
        note('Provider 切换及会话分支迁移完成；旧会话保持原样')
    except BaseException as e:
        rollback_operation(snapshot,manifest_before,e)
        raise RuntimeError(str(e)+'；已自动恢复切换前状态') from e

def backup_entries():
    B.mkdir(parents=True,exist_ok=True); result=[]
    for p in sorted(B.iterdir(),reverse=True):
        if p.is_dir() and not p.is_symlink():
            try: managed(p.name); valid=True
            except (RuntimeError, OSError, ValueError): valid=False
            size=sum(f.lstat().st_size for f in p.rglob('*') if f.is_file() and not f.is_symlink())
            result.append(dict(name=p.name,managed=valid,mtime=backup_timestamp(p) if valid else p.stat().st_mtime,size=size))
    emit('backups',items=result)
def managed(name):
    if pathlib.Path(name).name!=name or not name.startswith('v2_') or name.endswith('.partial'): raise RuntimeError('只允许管理 V2 已完成备份')
    p=B/name
    if p.is_symlink() or not p.is_dir() or (p/MARK).is_symlink() or not (p/MARK).is_file(): raise RuntimeError('备份无有效标记')
    marker=json.loads((p/MARK).read_text());
    if marker.get('format')!=2: raise RuntimeError('备份格式不匹配')
    if not (p/'sessions').is_dir() or not (p/'state_5.sqlite').is_file() or not (p/'thread_history_1.sqlite').is_file():raise RuntimeError('备份缺少必要历史文件')
    return p
def backup_timestamp(p):
    try:return datetime.datetime.fromisoformat(json.loads((p/MARK).read_text())['created']).timestamp()
    except (OSError, ValueError, KeyError, TypeError):return p.stat().st_mtime
def prune(keep, legacy=False):
    if keep != 1: raise RuntimeError('当前策略仅保留最新一份已验证备份')
    entries=[]
    for p in B.glob('v2_*'):
        try: entries.append(managed(p.name))
        except Exception: pass
    entries.sort(key=lambda p:(backup_timestamp(p),p.name),reverse=True)
    if not entries: raise RuntimeError('没有已验证的新备份；请先创建备份')
    both(entries[0])
    if not (entries[0]/'sessions').is_dir(): raise RuntimeError('最新备份缺少 sessions，停止清理')
    import re
    obsolete=entries[1:]
    if legacy:
        for p in B.iterdir():
            if p.is_symlink() or not p.is_dir(): continue
            if re.fullmatch(r'before_(?:sync|native_switch|reverse_batch|manager)_\d{8}_\d{6}(?:_\d{6})?(?:\.partial)?',p.name): obsolete.append(p)
    for p in obsolete:
        s.check_closed(); shutil.rmtree(p); note('清理完成：'+p.name)
    note('保留最新备份：'+entries[0].name)
def restore(name):
    # Restore a complete historical snapshot, retaining current credentials and route.
    pre_mutation(); s.preflight(); p=managed(name); both(p)
    if not (p/'sessions').is_dir(): raise RuntimeError('备份缺少 sessions')
    safety=backup('restore'); s.check_closed()
    staging=H/('.codex-restore-stage-'+uuid.uuid4().hex)
    previous=H/('.codex-before-restore-'+stamp())
    require_space(safety,H)
    s.backup_tree(safety,staging)
    try:
        (staging/MARK).unlink(missing_ok=True)
        # Only restore known history components; keep all current credentials and settings.
        names={'sessions','archived_sessions','attachments','session_index.jsonl'}
        for base in ('state_5.sqlite','thread_history_1.sqlite'):
            names.update(base+suffix for suffix in ('','-wal','-shm'))
        for n in sorted(names):
            src=p/n; dest=staging/n
            if src.is_symlink(): raise RuntimeError('备份历史组件为符号链接，停止恢复')
            if dest.is_symlink() or dest.is_file(): dest.unlink()
            elif dest.is_dir(): shutil.rmtree(dest)
            if src.is_dir(): shutil.copytree(src,dest,symlinks=True)
            elif src.is_file(): shutil.copy2(src,dest)
        both(staging)
        def ownership(path):
            with __import__('contextlib').closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as c:
                return {i:(p,u,a) for i,p,u,a in c.execute('SELECT id,model_provider,creator_user_id,creator_account_id FROM threads') if u or a}
        if ownership(R/'state_5.sqlite') != ownership(staging/'state_5.sqlite'):
            raise RuntimeError('备份与当前账号绑定会话不一致，拒绝恢复；当前数据未替换')
        s.check_closed()
        R.rename(previous)
        try: staging.rename(R)
        except BaseException: previous.rename(R); raise
        # A manual history restore may remove forked thread IDs. Keep only
        # migration links whose child still exists in the restored database.
        restored_rows=s.rows()
        valid=[]
        for item in load_migrations():
            if item['status']=='complete' and item.get('target_id') in restored_rows and restored_rows[item['target_id']][0]==item['target_provider']:
                valid.append(item)
        save_migrations(valid)
        emit('note',message='已恢复备份历史；当前认证与配置保留。旧目录仍在 '+str(previous)+'。无效分支映射已清理。')
    finally:
        if staging.exists(): shutil.rmtree(staging)
def _find_session_jsonl(thread_id):
    """Locate a rollout file by filename or authoritative session_meta id."""
    if not isinstance(thread_id, str) or not thread_id or len(thread_id) > 128 or any(
        ch not in '0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_-' for ch in thread_id
    ):
        raise RuntimeError('无效的 Session ID')
    roots = [R/'sessions', R/'archived_sessions']
    for root in roots:
        if not root.is_dir():
            continue
        for candidate in root.glob('**/*' + thread_id + '*.jsonl'):
            if candidate.is_file() and not candidate.is_symlink():
                return candidate
        scanned = 0
        for candidate in root.glob('**/*.jsonl'):
            if not candidate.is_file() or candidate.is_symlink():
                continue
            scanned += 1
            if scanned > 50000:
                break
            try:
                with candidate.open('r', encoding='utf-8') as probe:
                    for _ in range(8):
                        line = probe.readline()
                        if not line:
                            break
                        try:
                            record = json.loads(line)
                        except (json.JSONDecodeError, TypeError):
                            continue
                        payload = record.get('payload') if isinstance(record.get('payload'), dict) else {}
                        if record.get('type') == 'session_meta' and (
                            payload.get('id') == thread_id or payload.get('session_id') == thread_id
                        ):
                            return candidate
            except (OSError, UnicodeError):
                continue
    return None


def _read_rollout_records(path, byte_limit=None, ordinal_limit=None):
    """Read bounded JSONL records. Byte offsets in history_base are UTF-8 byte offsets."""
    raw = path.read_bytes()
    if byte_limit is not None:
        if not isinstance(byte_limit, int) or byte_limit < 0:
            raise RuntimeError('会话历史包含无效的 history_base 字节边界')
        raw = raw[:min(byte_limit, len(raw))]
    records = []
    for raw_line in raw.splitlines():
        if not raw_line.strip():
            continue
        try:
            obj = json.loads(raw_line.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(obj, dict):
            continue
        ordinal = obj.get('ordinal')
        if ordinal_limit is not None and isinstance(ordinal, int) and ordinal >= ordinal_limit:
            continue
        records.append(obj)
    return records


def _records_for_thread(thread_id, *, byte_limit=None, ordinal_limit=None, visited=None, depth=0):
    """Resolve paginated fork history recursively, then append this thread's own records."""
    if depth > 8:
        raise RuntimeError('会话历史继承层级超过安全上限')
    visited = set() if visited is None else visited
    if thread_id in visited:
        raise RuntimeError('检测到循环引用的会话历史')
    visited.add(thread_id)
    path = _find_session_jsonl(thread_id)
    if path is None:
        raise RuntimeError('找不到历史继承所需的原始会话文件：' + thread_id)
    records = _read_rollout_records(path, byte_limit, ordinal_limit)
    meta = next((
        r.get('payload') for r in records
        if r.get('type') == 'session_meta' and isinstance(r.get('payload'), dict)
    ), {})
    inherited = []
    history_base = meta.get('history_base') if isinstance(meta, dict) else None
    if isinstance(history_base, dict):
        parent_id = history_base.get('thread_id')
        if isinstance(parent_id, str) and parent_id:
            parent_byte_limit = history_base.get('end_byte_offset')
            parent_ordinal_limit = history_base.get('end_ordinal_exclusive')
            inherited = _records_for_thread(
                parent_id,
                byte_limit=parent_byte_limit if isinstance(parent_byte_limit, int) else None,
                ordinal_limit=parent_ordinal_limit if isinstance(parent_ordinal_limit, int) else None,
                visited=visited,
                depth=depth + 1,
            )
    # Parent history must precede the fork's own metadata/settings/events.
    return inherited + records


def thread_detail(thread_id):
    """Read a Codex rollout transcript, including paginated history inherited by forks."""
    records = _records_for_thread(thread_id)
    messages = []

    def add(role, value, timestamp=None):
        if isinstance(value, str):
            text = value.strip()
        elif isinstance(value, list):
            parts = []
            for item in value:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict) and isinstance(item.get('text'), str):
                    kind = item.get('type', '')
                    if kind in ('text', 'input_text', 'output_text', 'refusal') or not kind:
                        parts.append(item['text'])
            text = '\n'.join(x for x in parts if x.strip()).strip()
        else:
            text = ''
        if text and role in ('user', 'assistant', 'system'):
            # Suppress exact adjacent duplicates emitted by multiple Codex event layers.
            if not (messages and messages[-1]['role'] == role and messages[-1]['text'] == text):
                messages.append({'role': role, 'text': text, 'timestamp': timestamp})

    for obj in records:
        typ = obj.get('type')
        payload = obj.get('payload') if isinstance(obj.get('payload'), dict) else {}
        stamp = obj.get('timestamp')
        if typ == 'event_msg':
            event_type = payload.get('type')
            if event_type == 'user_message':
                add('user', payload.get('message'), stamp)
            elif event_type in ('agent_message', 'assistant_message'):
                add('assistant', payload.get('message'), stamp)
        elif typ == 'response_item':
            item_type = payload.get('type')
            if item_type == 'message':
                add(payload.get('role'), payload.get('content', []), stamp)
        elif typ in ('user_message', 'assistant_message'):
            add('user' if typ == 'user_message' else 'assistant',
                payload.get('message', obj.get('message')), stamp)

    total_chars = sum(len(m['text']) for m in messages)
    truncated = False
    while messages and (len(messages) > 3000 or total_chars > 8 * 1024 * 1024):
        removed = messages.pop(0)
        total_chars -= len(removed['text'])
        truncated = True
    path = _find_session_jsonl(thread_id)
    emit('thread_detail', thread_id=thread_id, path=str(path) if path else '',
         messages=messages, truncated=truncated, inherited_history=True)

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('command',choices=['status','doctor','thread-detail','backup','sync','official','relay','backups','restore','prune','preview-official','preview-relay']); ap.add_argument('--ids-json'); ap.add_argument('--name'); ap.add_argument('--keep',type=int,default=1); ap.add_argument('--legacy',action='store_true'); ap.add_argument('--repair',action='store_true'); ap.add_argument('--auto-keep',type=int,default=0); a=ap.parse_args(); os.umask(0o077)
    ids=json.loads(a.ids_json) if a.ids_json is not None else None
    if ids is not None and (not isinstance(ids,list) or any(not isinstance(i,str) for i in ids)): raise RuntimeError('无效会话选择')
    M.mkdir(parents=True,exist_ok=True)
    with open(M/'manager.lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if a.command.startswith('preview-'): preview(a.command.split('-',1)[1]); return
        if a.command=='thread-detail':
            if ids is None or len(ids)!=1: raise RuntimeError('查看详情需要且只能选择一个会话')
            thread_detail(ids[0]); return
        if a.command=='backups': backup_entries(); return
        if a.command in ('status','doctor'): status(); return
        if a.command=='prune': s.check_closed(); prune(a.keep,a.legacy); backup_entries(); return
        if a.command=='restore': restore(a.name); status(); return
        if a.command=='backup': backup('manual')
        elif a.command=='sync':
            pre_mutation(); target=s.preflight(); todo=selected(target,ids)
            if todo:
                snapshot=backup('sync'); manifest_before=manifest_snapshot()
                try: sync(target,todo)
                except BaseException as e:
                    rollback_operation(snapshot,manifest_before,e)
                    raise RuntimeError(str(e)+'；已自动恢复操作前状态') from e
            else: note('没有尚未分支的会话')
        else: switch(a.command,ids,a.repair)
        if a.auto_keep and any(B.glob('v2_*')):
            s.preflight(); both(); s.check_closed(); prune(a.auto_keep)
        status()
if __name__=='__main__':
    try: main()
    except (Exception,KeyboardInterrupt) as e:
        emit('error',message=str(e)); sys.exit(1)
