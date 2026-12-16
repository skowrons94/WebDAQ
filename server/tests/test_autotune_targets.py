"""Target routing and queue lifecycle, entirely offline with synthetic child jobs."""

import sys
import unittest
if not sys.platform.startswith('linux'):
    raise unittest.SkipTest('Adaptive tuner process management requires Linux or WSL')

import importlib.util
import json
from pathlib import Path
import signal
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[2]/'tools/autotune'
sys.path.insert(0,str(ROOT))
from target_schema import canonical_registers,physical_key
from targeting import TargetClient
from measure import Client

class RoutingTest(unittest.TestCase):
    def test_selected_channel_only_is_canonicalized(self):
        data={'reg_115C':{'value_dec':40},'reg_145C':{'value_dec':120},'reg_105C':{'value_dec':20},'reg_8000':{'value_dec':7}}
        result=canonical_registers(data,4)
        self.assertEqual(result,{'reg_115C':{'value_dec':120},'reg_8000':{'value_dec':7}})
        self.assertEqual(physical_key('reg_1180',0),'reg_1080')
        self.assertEqual(physical_key('reg_1180',7),'reg_1780')
        self.assertEqual(physical_key('reg_8000',4),'reg_8000')

    def test_all_rest_paths_and_stats_use_selected_target(self):
        requests=[]
        def get(_,path,data=None):
            requests.append((path,data))
            if path=='/digitizer/boards':return [dict(id='2',name='V1724',dpp='DPP-PHA',chan=8)]
            if path=='/digitizer/connectivity':return {'2':{'connected':True}}
            if path=='/digitizer/2/registers':return {'reg_145C':{'value_dec':120},'reg_115C':{'value_dec':999},'reg_8120':{'value_dec':255}}
            if path=='/experiment/stats':return [dict(webdaq_id='0',channels=[dict(channel=1,event_rate=999)]),dict(webdaq_id='2',channels=[dict(channel=1,event_rate=111),dict(channel=4,event_rate=42)])]
            return {'saved':True}
        with patch.object(Client,'__init__',return_value=None),patch.object(Client,'get',get):
            c=TargetClient('2',4)
            self.assertEqual(c.get('/digitizer/0/registers')['reg_115C']['value_dec'],120)
            c.get('/digitizer/0/setting/reg_115C',{'value':90})
            c.get('/digitizer/0/setting/reg_8000',{'value':7})
            c.get('/histograms/0/1/energy?raw=1')
            c.get('/waveforms/1/0/1?kind=good')
            c.get('/waveforms/probe1/0/1')
            stats=c.get('/experiment/stats')
            self.assertEqual(stats[0]['webdaq_id'],'0')
            self.assertEqual(stats[0]['channels'],[dict(channel=1,event_rate=42)])
        paths=[p for p,_ in requests]
        for path in ['/digitizer/2/setting/reg_145C','/digitizer/2/setting/reg_8000','/histograms/2/4/energy?raw=1','/waveforms/1/2/4?kind=good','/waveforms/probe1/2/4']:
            self.assertIn(path,paths)
        self.assertNotIn('/digitizer/0/setting/reg_115C',paths)

    def test_disabled_channel_is_rejected_without_writes(self):
        def get(_,path,data=None):
            self.assertIsNone(data)
            if path=='/digitizer/boards':return [dict(id='0',name='N6724',dpp='DPP-PHA',chan=4)]
            if path=='/digitizer/connectivity':return {'0':{'connected':True}}
            return {'reg_8120':{'value_dec':2}}
        with patch.object(Client,'__init__',return_value=None),patch.object(Client,'get',get):
            with self.assertRaises(RuntimeError):TargetClient('0',2)

class QueueTest(unittest.TestCase):
    def run_queue(self,cancel=False):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary)
            source=root/'queue_runner.py';source.write_text((ROOT/'queue_runner.py').read_text())
            import target_schema
            fake_client=Mock();fake_client.get.return_value=False
            with patch.dict(sys.modules,{'measure':types.SimpleNamespace(Client=lambda:fake_client),'target_schema':target_schema}):
                spec=importlib.util.spec_from_file_location('offline_queue',source);queue=importlib.util.module_from_spec(spec);spec.loader.exec_module(queue)
            options=dict(kind='adaptive',peak=1000,roi=[800,1200],trials=2,reference_seconds=60,trial_seconds=60,validation_seconds=60,reference_net=400,trial_net=400,validation_net=400)
            targets=[dict(board='0',channel=1,options=dict(options),search={'enabled':['reg_1168'],'bounds':{'reg_1168':[16,64]}}),dict(board='2',channel=4,options=dict(options),search={'enabled':['reg_115C'],'bounds':{'reg_115C':[60,180]}})]
            (root/'plan.json').write_text(json.dumps(dict(targets=targets,repeat=2)))
            handlers={};calls=[];signals=[]
            class Child:
                def __init__(self,args,env,pass_fds):
                    import fcntl
                    self.returncode=None;self.first=True
                    # The parent lock must remain exclusive between all child jobs.
                    with(root/'agent.lock').open('a+')as other:
                        with self_test.assertRaises(BlockingIOError):fcntl.flock(other,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    self_test.assertTrue(pass_fds)
                    calls.append(args)
                    folder=root/f'agent-20261209-{len(calls):06d}';folder.mkdir()
                    Path(env['LUNADAQ_TUNER_SESSION_FILE']).write_text(str(folder))
                    fit=dict(centroid=1000+100*len(calls),roi=[800+100*len(calls),1200+100*len(calls)],net=1000,resolution_pct=9,warning=None)
                    (folder/'summary.json').write_text(json.dumps(dict(complete=True,improvement_confirmed=True,selected={'fit':fit},reference={'fit':fit},applied={'reg_115C':120})))
                def poll(self):
                    if self.first:
                        self.first=False
                        if cancel:handlers[signal.SIGINT]()
                        else:self.returncode=0
                    return self.returncode
                def send_signal(self,s):signals.append(s);self.returncode=130
                def wait(self):return self.returncode
            self_test=self
            with patch.object(sys,'argv',['queue_runner','--plan',str(root/'plan.json'),'--state',str(root/'state.json')]),patch.object(queue.signal,'signal',side_effect=lambda s,f:handlers.update({s:f})),patch.object(queue.subprocess,'Popen',Child),patch.object(queue,'write_report'),patch.dict(queue.os.environ,{'LUNADAQ_TUNER_SESSION_FILE':str(root/'current.txt')}):
                queue.main()
            state=json.loads((root/'state.json').read_text())
            if cancel:
                self.assertEqual(len(calls),1);self.assertEqual(state['status'],'stopped');self.assertEqual(signals,[signal.SIGINT])
            else:
                self.assertEqual(len(calls),4);self.assertEqual(state['status'],'completed')
                self.assertEqual([x[x.index('--board')+1]for x in calls],['0','2','0','2'])
                self.assertEqual([x[x.index('--channel')+1]for x in calls],['1','4','1','4'])
                self.assertEqual(calls[2][calls[2].index('--peak')+1],'1100')
                self.assertEqual(calls[3][calls[3].index('--peak')+1],'1200')
                learned=json.loads((root/'peak-targets.json').read_text());self.assertEqual(set(learned),{'0/1','2/4'})
    def test_targets_run_in_order_and_learn_separate_peaks(self):self.run_queue()
    def test_cancel_stops_child_and_never_starts_remaining_targets(self):self.run_queue(cancel=True)

class ReportTargetTest(unittest.TestCase):
    def test_reports_export_the_physical_channel_addresses(self):
        import numpy as np
        from report import update_report
        from joint_tune import make_report
        with tempfile.TemporaryDirectory()as temporary:
            root=Path(temporary)
            (root/'target.json').write_text(json.dumps(dict(board='2',channel=4)))
            initial={k:{'value_dec':v}for k,v in dict(reg_115C=120,reg_1160=160,reg_1168=32,reg_1164=40,reg_1180=0xE31100C,reg_1138=100,reg_1174=30,reg_1178=6).items()}
            (root/'initial-config.json').write_text(json.dumps(initial))
            (root/'observations.json').write_text(json.dumps([dict(label='reference',valid=False,registers={'reg_115C':140},fit=None)]))
            update_report(root)
            self.assertIn('reg_145C',(root/'report/register-history.csv').read_text())
            np.savez(root/'shape.npz',samples=np.zeros((0,1600)))
            row=dict(label='shape',rise_samples=140,flat_samples=160,tau_samples=32,metrics=[],indices=[],traces=0,usable=0,registers={'reg_115C':140})
            make_report(root,[row],[],pdf=False)
            self.assertIn('reg_145C',(root/'parameters.csv').read_text())

if __name__=='__main__':unittest.main()
