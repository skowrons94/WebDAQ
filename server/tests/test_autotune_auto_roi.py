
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
from auto_roi import find_roi,acquire,predict,previous_anchor

class AutoRoiTest(unittest.TestCase):
 def test_finds_good_roi_on_same_line_with_neighbouring_peak(self):
  x=np.arange(4096)+.5;y=np.rint(2+100*np.exp(-.5*((x-626)/25)**2)+60*np.exp(-.5*((x-850)/18)**2));hist=np.r_[0,y,0]
  result=find_roi(hist,620,400)
  self.assertLess(abs(result['center']-626),3);self.assertLessEqual(result['roi'][1]-result['roi'][0],400)
  self.assertIsNone(result['fit'].get('warning'));self.assertGreaterEqual(result['roi'][1]-result['roi'][0],2.5*result['fit']['fwhm'])
 def test_never_selects_an_unrelated_dominant_peak(self):
  x=np.arange(4096)+.5;y=np.rint(2+100*np.exp(-.5*((x-1600)/35)**2))
  with self.assertRaises(ValueError):find_roi(np.r_[0,y,0],620,400)
 def test_ambiguity_is_rejected(self):
  def detect(y):return [dict(candidate=dict(x=c,fwhm=10),fit={})for c in [600,660]]
  def fit(center,roi):return dict(centroid=center,fwhm=10,net=1000,warning=None,roi=roi)
  with self.assertRaisesRegex(ValueError,'Multiple lines'):find_roi(np.ones(1000)*10,630,400,detect,fit)
 def test_histogram_reset_stops_the_preliminary_run(self):
  client=Mock();client.get.side_effect=[{'fArray':[0,10,20,0]},{'fArray':[0,1,2,0]}];clock=Mock();clock.monotonic.side_effect=[0,0,0,1];stop=Mock()
  with tempfile.TemporaryDirectory()as d:
   with self.assertRaisesRegex(RuntimeError,'reset'):acquire(client,Mock(),stop,Path(d),seconds=60,clock=clock)
  stop.assert_called_once()
 def test_no_anchor_uses_nominal_hint_and_target_channel_is_not_mixed(self):
  value,info=predict([0,1,0],620,None);self.assertEqual(value,620)
  with tempfile.TemporaryDirectory()as d:
   root=Path(d);folder=root/'agent-20260101-000000';folder.mkdir();(folder/'target.json').write_text(json.dumps(dict(board='2',channel=4)))
   (folder/'summary.json').write_text(json.dumps(dict(selected=dict(label='reference',valid=True,fit=dict(roi=[500,750],centroid=620)))))
   (folder/'reference-hist.json').write_text('[0,1,0]')
   self.assertIsNone(previous_anchor(root,root/'current','0',1));self.assertIsNotNone(previous_anchor(root,root/'current','2',4));self.assertIsNone(previous_anchor(root,root/'current','2',4,hint=3000))
 def test_queue_propagates_one_minute_mode(self):
  from queue_runner import command
  options=dict(kind='adaptive',auto_roi=True,auto_roi_max_width=600,peak=620,roi=[500,750],trials=1,reference_seconds=1200,trial_seconds=600,validation_seconds=2400,reference_net=8000,trial_net=6000,validation_net=16000)
  args=command(ROOT,dict(board='0',channel=1,options=options),Path('/tmp/config'))
  self.assertIn('--auto-roi',args);self.assertEqual(args[args.index('--auto-roi-max-width')+1],'600')
