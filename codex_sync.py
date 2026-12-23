#!/usr/bin/env python3
"""Version-compatible local Codex provider sync. Dry run unless --apply."""
import argparse, datetime, json, os, pathlib, queue, re, shutil, sqlite3, stat, subprocess, threading, time, tomllib

HOME = pathlib.Path.home()
ROOT = HOME / '.codex'
CLI = '/usr/lib/chatgpt/resources/codex'
DB = ROOT / 'state_5.sqlite'
# Minimum CLI version whose app-server workflow this backend was built against.
# Newer versions are accepted and then guarded by the existing RPC/result checks.
MIN_VERSION = 'codex-cli 0.166.0-alpha.5.1'
_VERSION_RE = re.compile(r'^codex-cli\s+v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$')

def _version_key(value):
    match = _VERSION_RE.fullmatch(value.strip())
    if not match:
        raise RuntimeError('无法识别 Codex CLI 版本号：' + value[:120])
    major, minor, patch, prerelease = match.groups()
    core = (int(major), int(minor), int(patch))
    # SemVer: a stable release sorts after every prerelease of the same core.
    if prerelease is None:
        pre = (1,)
    else:
        parts = []
        for part in prerelease.split('.'):
            parts.append((0, int(part)) if part.isdigit() else (1, part.lower()))
        pre = (0, *parts)
    return core, pre

def cli_version():
    return subprocess.check_output([CLI, '--version'], text=True, timeout=15).strip()

def check_cli_version(value=None):
    value = cli_version() if value is None else value.strip()
    try:
        actual = _version_key(value)
        minimum = _version_key(MIN_VERSION)
    except RuntimeError:
        raise
    if actual < minimum:
        raise RuntimeError(f'Codex CLI 版本过旧：{value}；最低支持版本为 {MIN_VERSION}')
    return value

def rows():
    with __import__("contextlib").closing(sqlite3.connect(DB.as_uri()+'?mode=ro', uri=True)) as c:
        c.execute('PRAGMA query_only=ON')
        if c.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise RuntimeError('state database check failed')
        return {r[0]: r[1:] for r in c.execute('SELECT id, model_provider, model, archived, creator_user_id, creator_account_id FROM threads')}

def check_closed():
    tool = shutil.which('lsof')
    if not tool: raise RuntimeError('缺少 lsof，请安装后重试')
    files = sorted(str(p) for p in ROOT.glob('*.sqlite*') if p.is_file())
    if not files: raise RuntimeError('未发现数据库，停止操作')
    p = subprocess.run([tool, '-nP', '-Fpcn', '--', *files], capture_output=True, text=True, timeout=30)
    if p.stdout.strip():
        detail=[]
        for line in p.stdout.splitlines():
            if line.startswith('p'): detail.append('PID '+line[1:])
            elif line.startswith('c'): detail.append('进程 '+line[1:])
            elif line.startswith('n'): detail.append('文件 '+pathlib.Path(line[1:]).name)
        raise RuntimeError('数据库正在使用，请关闭客户端后重试：\n'+'\n'.join(detail[:60]))
    if p.returncode != 1 or p.stderr.strip():
        raise RuntimeError('无法确认数据库空闲（lsof 返回 '+str(p.returncode)+'）：'+p.stderr.strip()[:600])

def preflight():
    if pathlib.Path(os.environ.get('CODEX_HOME', str(ROOT))).resolve() != ROOT.resolve():
        raise RuntimeError('unexpected CODEX_HOME')
    check_cli_version()
    # Conservative: reject inherited OpenAI and Codex overrides, apart from the known home.
    if any(('OPENAI' in k.upper() or 'CODEX' in k.upper()) and k != 'CODEX_HOME' for k in os.environ):
        raise RuntimeError('OpenAI/Codex environment overrides present; inspect names locally')
    raw = (ROOT/'config.toml').read_text()
    cfg = tomllib.loads(raw)
    target = cfg.get('model_provider', 'openai')
    status = subprocess.run([CLI,'login','status'], capture_output=True, text=True, timeout=30)
    s = (status.stdout+status.stderr).lower()
    if status.returncode:
        raise RuntimeError('login status failed')
    if target == 'openai':
        if 'logged in using chatgpt' not in s or 'a8pi.com' in raw.lower() or cfg.get('model_providers') or cfg.get('openai_base_url') or cfg.get('chatgpt_base_url'):
            raise RuntimeError('official configuration/authentication mismatch')
    elif target == 'OpenAI':
        p = cfg.get('model_providers', {}).get('OpenAI', {})
        auth = json.loads((ROOT/'auth.json').read_text())
        if 'api key' not in s or auth.get('auth_mode') != 'apikey' or not auth.get('OPENAI_API_KEY') or auth.get('tokens') or p.get('base_url','').rstrip('/') != 'https://www.a8pi.com/v1':
            raise RuntimeError('relay configuration/authentication mismatch')
    else:
        raise RuntimeError('unknown provider')
    return target

class RPC:
    def __init__(self):
        self.p = subprocess.Popen([CLI,'app-server','--listen','stdio://'], cwd=HOME, env={**os.environ,'CODEX_HOME':str(ROOT)}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self.q = queue.Queue(); self.n = 0
        def reader():
            for line in self.p.stdout:
                try: self.q.put(json.loads(line))
                except ValueError: pass
            self.q.put(None)
        threading.Thread(target=reader, daemon=True).start()
    def send(self,obj):
        self.p.stdin.write(json.dumps(obj)+'\n'); self.p.stdin.flush()
    def call(self,method,params):
        self.n += 1; n=self.n
        self.send({'id':n,'method':method,'params':params})
        end=time.monotonic()+120
        while True:
            try: msg=self.q.get(timeout=max(0,end-time.monotonic()))
            except queue.Empty: raise RuntimeError(method+' timeout') from None
            if msg is None: raise RuntimeError('app-server exited')
            if not isinstance(msg,dict): continue
            if msg.get('id')==n and 'method' not in msg:
                if 'error' in msg:
                    err = msg.get('error') or {}
                    data = err.get('data') if isinstance(err.get('data'), dict) else {}
                    detail = f"{method} RPC error {err.get('code')}"
                    if err.get('message'):
                        detail += ': ' + str(err['message'])[:300]
                    if data.get('type'):
                        detail += f" (type={str(data['type'])[:100]})"
                    raise RuntimeError(detail)
                return msg.get('result',{})
            if 'method' in msg and 'id' in msg:
                self.send({'id':msg['id'],'error':{'code':-32601,'message':'Not handled'}})
            if time.monotonic()>=end: raise RuntimeError(method+' timeout')
    def close(self):
        self.p.stdin.close()
        try: self.p.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.p.terminate()
            try: self.p.wait(timeout=10)
            except subprocess.TimeoutExpired: self.p.kill(); self.p.wait()
            raise RuntimeError('app-server did not exit normally')
        if self.p.returncode: raise RuntimeError('app-server exit nonzero')

def fork_thread(sid, target):
    """Create a new persisted thread from source history under the active provider.

    The source thread is never resumed with a different provider and is never
    modified. App-server owns all history copying and generates the new ID.
    """
    rpc = RPC()
    new_id = None
    try:
        result = rpc.call('initialize', {
            'clientInfo': {
                'name': 'codex_switch_manager',
                'title': 'Codex Switch Manager',
                'version': '0.3.0'
            },
            'capabilities': {'experimentalApi': True}
        })
        if result.get('codexHome') != str(ROOT):
            raise RuntimeError('unexpected server home')
        rpc.send({'method': 'initialized'})

        source = rpc.call('thread/read', {'threadId': sid, 'includeTurns': False})
        source_thread = source.get('thread') or {}
        if source_thread.get('id') != sid:
            raise RuntimeError('source thread read verification failed')
        source_provider = source_thread.get('modelProvider')
        expected_source = 'OpenAI' if target == 'openai' else 'openai'
        if source_provider and source_provider != expected_source:
            raise RuntimeError(f'source provider changed: expected {expected_source}, got {source_provider}')

        # thread/fork copies the persisted history into a distinct thread and
        # uses the currently configured provider (explicitly supplied here).
        result = rpc.call('thread/fork', {
            'threadId': sid,
            'modelProvider': target,
            'excludeTurns': True
        })
        thread = result.get('thread') or {}
        new_id = thread.get('id')
        if not isinstance(new_id, str) or not new_id or new_id == sid:
            raise RuntimeError('thread/fork did not return a new thread ID')
        forked_from = thread.get('forkedFromId')
        if forked_from and forked_from != sid:
            raise RuntimeError('fork parent verification failed')
        reported_provider = thread.get('modelProvider') or result.get('modelProvider')
        if reported_provider and reported_provider != target:
            raise RuntimeError(f'fork provider mismatch: expected {target}, got {reported_provider}')

        # Read the persisted child again before accepting it. This verifies that
        # the fork is durable and that it belongs to the target provider.
        check = rpc.call('thread/read', {'threadId': new_id, 'includeTurns': False})
        child = check.get('thread') or {}
        if child.get('id') != new_id:
            raise RuntimeError('forked thread could not be read back')
        if child.get('modelProvider') and child.get('modelProvider') != target:
            raise RuntimeError('forked thread persisted with the wrong provider')
        source_turns = rpc.call('thread/turns/list', {
            'threadId': sid, 'limit': 1, 'sortDirection': 'desc'
        }).get('data') or []
        child_turns = rpc.call('thread/turns/list', {
            'threadId': new_id, 'limit': 1, 'sortDirection': 'desc'
        }).get('data') or []
        if source_turns and not child_turns:
            raise RuntimeError('forked thread has no persisted turns; history verification failed')
        rpc.call('thread/unsubscribe', {'threadId': new_id})
        return new_id
    finally:
        rpc.close()

def backup_tree(source, destination):
    """Preserve ordinary files and symlinks; skip runtime sockets only."""
    def ignore_sockets(directory, names):
        skipped = []
        for name in names:
            path = pathlib.Path(directory) / name
            if stat.S_ISSOCK(path.lstat().st_mode):
                skipped.append(name)
                print('Backup skipped runtime socket:', path.relative_to(source), flush=True)
        return skipped
    partial = destination.with_name(destination.name + '.partial')
    shutil.copytree(source, partial, symlinks=True, ignore=ignore_sockets)
    partial.chmod(0o700)
    partial.rename(destination)

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--id',action='append',default=[],help='explicit thread UUID; repeat as needed')
    ap.add_argument('--all-unbound',action='store_true',help='all unarchived, unbound threads using the other known provider')
    ap.add_argument('--apply',action='store_true')
    a=ap.parse_args()
    if a.id and a.all_unbound: ap.error('choose --id or --all-unbound')
    if a.apply and not(a.id or a.all_unbound): ap.error('explicit scope required')
    os.umask(0o077)
    check_closed(); target=preflight(); before=rows()
    other='OpenAI' if target=='openai' else 'openai'
    eligible={sid for sid,(p,m,arch,u,acc) in before.items() if p==other and arch==0 and not u and not acc}
    if a.id and not set(a.id)<=eligible: raise RuntimeError('requested ID not eligible (already target, unknown, archived or account-bound)')
    selected=sorted(set(a.id) if a.id else eligible)
    print('Target:',target,'Total:',len(before),'Eligible:',len(eligible),'Selected:',len(selected),flush=True)
    for sid in selected: print(sid, before[sid][0], '->',target,flush=True)
    if not a.apply or not selected: print('No changes made.'); return
    backup=HOME/'.codex-switch'/'backups'/('before_sync_'+datetime.datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
    backup.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    backup_tree(ROOT,backup)
    print('Backup:',backup,flush=True)
    check_closed()
    for sid in selected:
        now=rows()
        if now.keys()!=before.keys() or now[sid]!=before[sid]: raise RuntimeError('unexpected thread state change')
        sync(sid,target)
        after=rows()
        if after.keys()!=now.keys() or after[sid][0]!=target or after[sid][2:]!=now[sid][2:]: raise RuntimeError('post-resume verification failed')
        if any(after[k]!=now[k] for k in now if k!=sid): raise RuntimeError('unexpected change to another thread')
        print('PASS',sid,flush=True)
    print('Finished. No turn/start requested. Original IDs retained.')

if __name__=='__main__':
    try: main()
    except (RuntimeError, OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as e:
        # Avoid dumping RPC payloads or credentials. Local errors may contain file paths.
        print('STOP:',str(e),flush=True)
        raise SystemExit(1)
