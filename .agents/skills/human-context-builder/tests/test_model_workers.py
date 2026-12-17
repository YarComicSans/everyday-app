import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import briefing as b
from test_briefing import SPEC, SOURCE, DRAFT, YES
from test_visual_briefing import PLAN

mw=b.mw

class ModelWorkerTests(unittest.TestCase):
    def test_provider_precedence(self):
        with patch.dict(os.environ,{},clear=True):
            self.assertEqual(mw.select_worker().provider,'claude')
        with patch.dict(os.environ,{'CLAUDECODE':'1','CODEX_THREAD_ID':'other'},clear=True):
            self.assertEqual(mw.select_worker().provider,'claude')
            self.assertEqual(mw.select_worker('codex').provider,'codex')
        with patch.dict(os.environ,{'CODEX_THREAD_ID':'id'},clear=True):
            self.assertEqual(mw.select_worker().provider,'codex')
        with patch.dict(os.environ,{'EVERYDAY_AI_PROVIDER':'codex','CLAUDECODE':'1'},clear=True):
            self.assertEqual(mw.select_worker().provider,'codex')
        self.assertEqual(mw.select_worker(codex='/fake/codex').executable,'/fake/codex')
        with self.assertRaises(ValueError):mw.select_worker('claude',codex='codex')

    def test_claude_requires_successful_structured_envelope(self):
        valid={'type':'result','subtype':'success','is_error':False,'session_id':'s','structured_output':YES}
        self.assertEqual(mw.parse_result('claude',json.dumps(valid)),('s',YES))
        for changes in ({'is_error':True},{'subtype':'error_max_turns'},{'structured_output':None},{'session_id':''}):
            with self.assertRaises(ValueError):mw.parse_result('claude',json.dumps({**valid,**changes}))

    def test_four_real_subprocess_contracts_with_stub_cli(self):
        import visual_briefing as v
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); exe=root/'claude-stub'; exe.write_text('''#!/usr/bin/env python3
import json,sys,uuid
args=sys.argv
assert args[args.index('--tools')+1]==''
assert '--no-session-persistence' in args and '--strict-mcp-config' in args
schema=json.loads(args[args.index('--json-schema')+1]); keys=schema['properties']
payloads=json.loads('''+repr(json.dumps({'draft':DRAFT,'visual':PLAN,'audit':YES}))+''')
key='audit' if 'approved' in keys else 'visual' if 'problem' in keys else 'draft'
print(json.dumps({'type':'result','subtype':'success','is_error':False,'session_id':str(uuid.uuid4()),'structured_output':payloads[key]}))
''');exe.chmod(0o700)
            folder=root/'context'; result=v.build(SPEC,folder,True,None,SOURCE,'claude',str(exe))
            self.assertEqual(result['status'],'complete')
            self.assertEqual(b.verify(folder,SPEC,SOURCE),result)
            prior=b.read(folder/'prior/result.json'); a=prior['attempts'][0]
            workers=[a['writer'],a['audit'],result['writer'],result['audit']]
            self.assertEqual({w['provider'] for w in workers},{'claude'})
            self.assertEqual(len({w['session_id'] for w in workers}),4)
            changed=dict(result['writer'],session_id='fabricated')
            with self.assertRaises(ValueError):b.completed_worker(folder,changed)

    def test_missing_provider_never_falls_back(self):
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp)/'context'; r=b.build(SPEC,folder,True,provider='claude',worker_executable='/missing/claude')
            self.assertEqual(r['status'],'partial')
            self.assertEqual(r['attempts'][0]['writer']['provider'],'claude')
            self.assertFalse((folder/'briefing.json').exists())
