#!/usr/bin/env python3
"""Offline tests for provider switching, thread/fork migration and rollback."""
import json, os, pathlib, sqlite3, subprocess, sys, tempfile, textwrap, uuid

PKG = pathlib.Path(__file__).resolve().parents[1]
FAKE = r'''
import os,sys,json,sqlite3,pathlib,uuid
r=pathlib.Path.home()/'.codex'; a=sys.argv[1:]; auth=r/'auth.json'
if a==['--version']:
 print(os.environ.get('CLI_TEST_VERSION','codex-cli 0.177.4'))
elif a==['login','status']:
 if not auth.exists(): sys.exit(1)
 mode=json.loads(auth.read_text()).get('auth_mode')
 print('Logged in using ChatGPT' if mode=='chatgpt' else 'Logged in using an API key')
elif a==['logout']:
 auth.unlink(missing_ok=True)
elif a==['login']:
 auth.write_text(json.dumps({'auth_mode':'chatgpt','tokens':{'access_token':'FAKE_TEST_ONLY'}}))
elif a==['app-server','--listen','stdio://']:
 for line in sys.stdin:
  q=json.loads(line); m=q.get('method'); p=q.get('params',{}); i=q.get('id')
  if m=='initialized': continue
  if m=='initialize': out={'codexHome':str(r)}
  elif m=='thread/read':
   with sqlite3.connect(r/'state_5.sqlite') as c:
    row=c.execute('SELECT model_provider FROM threads WHERE id=?',(p['threadId'],)).fetchone()
   if not row:
    print(json.dumps({'id':i,'error':{'code':-32602,'message':'Unknown thread'}}),flush=True); continue
   out={'thread':{'id':p['threadId'],'modelProvider':row[0]}}
  elif m=='thread/fork':
   sid=p['threadId']; target=p['modelProvider']
   if os.environ.get('CLI_TEST_FAIL_SOURCE')==sid:
    print(json.dumps({'id':i,'error':{'code':-32600,'message':'Synthetic fork failure','data':{'type':'testFailure'}}}),flush=True); continue
   new_id='fork-'+uuid.uuid4().hex
   with sqlite3.connect(r/'state_5.sqlite') as c:
    row=c.execute('SELECT title,model,archived,creator_user_id,creator_account_id,updated_at,updated_at_ms FROM threads WHERE id=?',(sid,)).fetchone()
    assert row is not None
    c.execute('INSERT INTO threads(id,title,model_provider,model,archived,creator_user_id,creator_account_id,updated_at,updated_at_ms) VALUES(?,?,?,?,?,?,?,?,?)',(new_id,row[0],target,row[1],0,('official-user' if target=='openai' else None),('official-account' if target=='openai' else None),row[5],row[6]))
   (r/'sessions'/('rollout-'+new_id+'.jsonl')).write_text(json.dumps({'type':'session_meta','payload':{'id':new_id,'forked_from_id':sid}})+'\n')
   out={'thread':{'id':new_id,'sessionId':sid,'forkedFromId':sid,'modelProvider':target}}
  elif m=='thread/turns/list': out={'data':[{'id':'turn-test'}]}
  elif m=='thread/unsubscribe': out={}
  else:
   print(json.dumps({'id':i,'error':{'code':-32601,'message':'Unexpected RPC '+str(m)}}),flush=True); continue
  print(json.dumps({'id':i,'result':out}),flush=True)
else: sys.exit(2)
'''
OFF = 'model_provider = "openai"\nmodel = "gpt-6.2-sol"\n'
RELAY = 'model_provider = "OpenAI"\nmodel = "gpt-6.1-sol"\n[model_providers.OpenAI]\nbase_url = "https://www.a8pi.com/v1"\n'

def main():
    sys.path.insert(0,str(PKG))
    import codex_sync as version_checks
    assert version_checks._version_key('codex-cli 0.177.4') > version_checks._version_key('codex-cli 0.166.0-alpha.5.1')
    assert version_checks._version_key('codex-cli 0.165.9') < version_checks._version_key(version_checks.MIN_VERSION)
    print('PASS semantic CLI version parsing')
    with tempfile.TemporaryDirectory(prefix='csm-fork-test-') as tmp:
        home=pathlib.Path(tmp); root=home/'.codex'; manager=home/'.codex-switch'; backups=manager/'backups'; bindir=home/'bin'
        bindir.mkdir(); backups.mkdir(parents=True); root.mkdir(); (root/'sessions').mkdir()
        (root/'sessions'/'rollout-a.jsonl').write_text('\n'.join([
            json.dumps({'type':'event_msg','timestamp':'2026-12-17T10:00:00Z','payload':{'type':'user_message','message':'你好，测试问题'}}),
            json.dumps({'type':'response_item','timestamp':'2026-12-17T10:00:01Z','payload':{'type':'message','role':'assistant','content':[{'type':'output_text','text':'这是测试回复。'}]}})
        ])+'\n')
        (root/'config.toml').write_text(RELAY)
        api_auth=json.dumps({'auth_mode':'apikey','OPENAI_API_KEY':'FAKE_TEST_ONLY'})
        (root/'auth.json').write_text(api_auth)
        for mode,config in [('official',OFF),('relay',RELAY)]:
            d=manager/'profiles'/mode; d.mkdir(parents=True); (d/'config.toml').write_text(config)
        (manager/'profiles'/'relay'/'auth.json').write_text(api_auth)
        with sqlite3.connect(root/'state_5.sqlite') as c:
            c.execute('CREATE TABLE threads(id TEXT PRIMARY KEY,title TEXT,model_provider TEXT,model TEXT,archived INTEGER,creator_user_id TEXT,creator_account_id TEXT,updated_at INTEGER,updated_at_ms INTEGER)')
            c.executemany('INSERT INTO threads VALUES(?,?,?,?,?,?,?,?,?)',[
                ('a','会话 A','OpenAI','m',0,None,None,1796000000,1796000000000),
                ('b','会话 B','OpenAI','m',0,None,None,1796000000,None),
                ('bound','账号保护','openai','m',0,'u','acct',1796000000,None),
                ('arch','归档','OpenAI','m',1,None,None,1796000000,None)])
        with sqlite3.connect(root/'thread_history_1.sqlite') as c: c.execute('CREATE TABLE thread_items(id INTEGER)')
        fake=bindir/'fake-codex'; fake.write_text('#!'+sys.executable+'\n'+FAKE); fake.chmod(0o700)
        lsof=bindir/'lsof'; lsof.write_text('#!/bin/sh\nexit 1\n'); lsof.chmod(0o700)
        env={k:v for k,v in os.environ.items() if not ('CODEX' in k.upper() or 'OPENAI' in k.upper())}
        env.update(HOME=str(home),PATH=str(bindir)+os.pathsep+env.get('PATH',''),CLI_TEST_VERSION='codex-cli 0.177.4')
        wrapper='import sys,os;sys.path.insert(0,'+repr(str(PKG))+');import manager_v2 as m;m.s.CLI='+repr(str(fake))+";m.s.cli_version=lambda:os.environ.get('CLI_TEST_VERSION','codex-cli 0.177.4');m.s.check_cli_version=lambda value=None:(m.s.cli_version() if value is None else value);m.main()"
        def call(*args,fail=False,extra=None):
            p=subprocess.run([sys.executable,'-c',wrapper,*args],env={**env,**(extra or {})},capture_output=True,text=True,timeout=60)
            if fail: assert p.returncode!=0,(p.stdout,p.stderr)
            else: assert p.returncode==0,(p.stdout,p.stderr)
            return p.stdout,p.stderr
        def dbrows():
            with sqlite3.connect(root/'state_5.sqlite') as c:
                return dict(c.execute('SELECT id,model_provider FROM threads'))
        def forks(): return {k:v for k,v in dbrows().items() if k.startswith('fork-')}
        def manifest():
            p=manager/'fork-migrations.json'
            return json.loads(p.read_text())['migrations'] if p.exists() else []

        out,_=call('status'); assert '"healthy": true' in out; print('PASS CLI 0.177.4 status')
        out,_=call('thread-detail','--ids-json','["a"]'); assert '你好，测试问题' in out and '这是测试回复' in out; print('PASS local transcript viewer')
        out,_=call('preview-official'); assert '"count": 2' in out; print('PASS migration preview excludes protected and archived threads')

        # Official switch forks both eligible relay threads. Source rows stay unchanged.
        call('official','--auto-keep','1')
        rows=dbrows(); children=forks()
        assert rows['a']=='OpenAI' and rows['b']=='OpenAI'
        assert sum(v=='openai' for v in children.values())==2
        # Official forks can be account-stamped by ChatGPT; they remain managed children.
        assert all(dbrows()[k]=='openai' for k in children)
        assert rows['bound']=='openai' and rows['arch']=='OpenAI'
        assert len([x for x in manifest() if x['status']=='complete'])==2
        assert json.loads((root/'auth.json').read_text())['auth_mode']=='chatgpt'
        print('PASS official switch uses thread/fork; source sessions preserved')

        # Repeated switch in the same direction does not duplicate completed forks.
        before=len(forks()); call('official','--auto-keep','1'); assert len(forks())==before
        print('PASS migration map prevents duplicate fork creation')

        # Switching back forks the current-provider branches back; all earlier IDs remain.
        call('relay','--auto-keep','1')
        rows=dbrows(); assert rows['a']=='OpenAI' and rows['b']=='OpenAI'
        assert sum(v=='OpenAI' for v in forks().values())==2
        relay_children={k for k,v in forks().items() if v=='OpenAI'}
        assert len(relay_children)==2
        with sqlite3.connect(root/'state_5.sqlite') as c:
            assert all(not any(c.execute('SELECT creator_user_id,creator_account_id FROM threads WHERE id=?',(k,)).fetchone()) for k in relay_children)
        assert json.loads((root/'auth.json').read_text())['auth_mode']=='apikey'
        print('PASS reverse switch creates new relay branches and preserves all parents')

        # A mid-batch fork failure must restore auth, config, DB, sessions and migration map.
        before_rows=dbrows(); before_config=(root/'config.toml').read_bytes(); before_auth=(root/'auth.json').read_bytes()
        before_manifest=(manager/'fork-migrations.json').read_bytes()
        migrated={x['source_id'] for x in manifest() if x['status']=='complete' and x['target_provider']=='openai'}
        fail_source=sorted(k for k,v in before_rows.items() if v=='OpenAI' and k not in migrated and k not in ('arch',))[0]
        call('official','--auto-keep','1',fail=True,extra={'CLI_TEST_FAIL_SOURCE':fail_source})
        assert dbrows()==before_rows
        assert (root/'config.toml').read_bytes()==before_config
        assert (root/'auth.json').read_bytes()==before_auth
        assert (manager/'fork-migrations.json').read_bytes()==before_manifest
        print('PASS failed fork transaction rolls back auth/config/history/mapping')

        # Protected rows can never be selected.
        call('sync','--ids-json','["bound"]',fail=True)
        print('PASS account-bound sessions remain protected')

        # The real version gate rejects a known-too-old release without invoking a CLI.
        try: version_checks.check_cli_version('codex-cli 0.165.9'); raise AssertionError('old CLI was accepted')
        except RuntimeError: pass
        print('PASS older CLI safely rejected')

if __name__=='__main__': main()
