
import sys
import unittest
if not sys.platform.startswith('linux'):
    raise unittest.SkipTest('Adaptive tuner process management requires Linux or WSL')

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock
import numpy as np
ROOT=Path(__file__).resolve().parents[2]/'tools/autotune';sys.path.insert(0,str(ROOT))
from shape_objective import assess,penalty,collect,plot

class ShapeObjectiveTest(unittest.TestCase):
 def wave(self,i=0):
  x=np.arange(1000);k=50;flat=100;t=200
  return (1000+(200+i)*(np.clip((x-t)/k,0,1)-np.clip((x-t-k-flat)/k,0,1))+.1*np.sin(x+i)).tolist()
 def test_real_measurement_metrics_and_insufficient_sample(self):
  r=assess([self.wave(i)for i in range(20)],50,100,{})
  self.assertTrue(r['valid']);self.assertEqual(r['usable'],20);self.assertLess(abs(r['tilt_pct']),.2)
  self.assertLess(r['model_rmse_pct'],.2);self.assertIsNotNone(penalty(r)[0])
  self.assertFalse(assess([self.wave()],50,100,{})['valid'])
  self.assertFalse(assess([self.wave(i)for i in range(20)],50,100,{'lost_rate':1})['valid'])
 def test_shape_cannot_silently_disappear_and_secondary_penalty_is_bounded(self):
  self.assertEqual(penalty(None),(None,None));self.assertEqual(penalty({'valid':False}),(None,None))
  self.assertEqual(penalty({'valid':True,'score':100,'score_se':2}),(.3,.04))
 def test_collection_deduplicates_restores_probe_and_saves_real_waves(self):
  clock=Mock();clock.monotonic.side_effect=range(100);cfg={'value':0};calls=[];w=self.wave()
  def get(path):
   if 'waveforms' in path:return {'fArray':[0,*w,0]}
   if path=='/experiment/stats':return [{'webdaq_id':'0','channels':[{'channel':1}]}]
   if path=='/digitizer/0/registers':return {'reg_8000':{'value_dec':cfg['value']}}
   raise AssertionError(path)
  def put(value):cfg['value']=value['reg_8000'];calls.append(cfg['value'])
  client=Mock();client.get.side_effect=get;start=Mock();stop=Mock()
  with tempfile.TemporaryDirectory()as d:
   result=collect(client,put,start,stop,0,dict(reg_115C=50,reg_1160=100,reg_1164=40,reg_1180=0),d,'trial',seconds=8,clock=clock)
   self.assertEqual(result['traces'],1);self.assertFalse(result['valid']);self.assertEqual(calls,[3<<12,0]);start.assert_called_once();stop.assert_called_once()
   self.assertTrue((Path(d)/'trial-shape-traces.npz').exists());fig=plot(d,'trial',result)
   import matplotlib.pyplot as plt
   plt.close(fig)
 def test_interruption_restores_probe_before_propagating(self):
  cfg={'value':0};client=Mock();client.get.side_effect=lambda path:{'reg_8000':{'value_dec':cfg['value']}}
  def put(v):cfg['value']=v['reg_8000']
  start=Mock(side_effect=KeyboardInterrupt);stop=Mock()
  with tempfile.TemporaryDirectory()as d:
   with self.assertRaises(KeyboardInterrupt):collect(client,put,start,stop,0,{},d,'trial')
  self.assertEqual(cfg['value'],0);stop.assert_called_once()
 def test_command_shape_option_survives_queue(self):
  import queue_runner
  options=dict(kind='adaptive',shape_enabled=True,peak=620,roi=[500,750],trials=1,reference_seconds=1200,trial_seconds=600,validation_seconds=2400,reference_net=8000,trial_net=6000,validation_net=16000)
  args=queue_runner.command(ROOT,dict(board='2',channel=4,options=options),Path('/tmp/config'))
  self.assertIn('--shape',args);self.assertIn('--extended',args)

class ShapeReportTest(unittest.TestCase):
 def test_actual_shape_plot_is_in_html_and_pdf(self):
  from report import update_report
  with tempfile.TemporaryDirectory()as d:
   folder=Path(d);initial={k:{'value_dec':v}for k,v in dict(reg_115C=50,reg_1160=100,reg_1168=32,reg_1164=40,reg_1180=13,reg_1138=100,reg_1174=30,reg_1178=6).items()}
   (folder/'initial-config.json').write_text(json.dumps(initial))
   quality=dict(source='FPGA',traces=0,usable=0,valid=False,metrics=[],indices=[],reason='No probe data')
   (folder/'observations.json').write_text(json.dumps([dict(label='reference',valid=False,registers={},fit=None,shape_quality=quality)]))
   update_report(folder,make_pdf=True)
   self.assertTrue((folder/'report/steps/000_reference-shape.png').exists())
   self.assertIn('000_reference-shape.png',(folder/'report/index.html').read_text())
   self.assertEqual((folder/'report/report.pdf').read_bytes()[:4],b'%PDF')

class UsefulShapeSamplingTest(unittest.TestCase):
 def test_collector_does_not_stop_at_raw_trace_count_before_useful_pulses(self):
  from shape_objective import collect
  noise=[(1000+.1*np.sin(np.arange(1000)+i)).tolist() for i in range(20)]
  useful=[ShapeObjectiveTest().wave(i)for i in range(20)];waves=iter(noise+useful);cfg={'value':0};clock=Mock();clock.monotonic.side_effect=range(200)
  def get(path):
   if 'waveforms' in path:return {'fArray':[0,*next(waves),0]}
   if path=='/experiment/stats':return [{'webdaq_id':'0','channels':[{'channel':1}]}]
   if path=='/digitizer/0/registers':return {'reg_8000':{'value_dec':cfg['value']}}
  def put(value):cfg['value']=value['reg_8000']
  client=Mock();client.get.side_effect=get
  with tempfile.TemporaryDirectory()as d:
   result=collect(client,put,Mock(),Mock(),0,dict(reg_115C=50,reg_1160=100,reg_1164=40,reg_1180=0),d,'trial',count=20,seconds=150,clock=clock)
  self.assertEqual(result['traces'],40);self.assertEqual(result['eligible'],20);self.assertTrue(result['valid']);self.assertEqual(cfg['value'],0)
