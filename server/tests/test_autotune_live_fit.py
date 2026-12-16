
import sys
import unittest
if not sys.platform.startswith('linux'):
    raise unittest.SkipTest('Adaptive tuner process management requires Linux or WSL')

import json
from pathlib import Path
import sys
import tempfile
import unittest
import numpy as np
ROOT=Path(__file__).resolve().parents[2]/'tools/autotune';sys.path.insert(0,str(ROOT))
from live_fit import publish,view
from locked_peak import PeakWindow

class LiveFitTest(unittest.TestCase):
 def test_model_curve_comes_from_the_same_peak_fit_and_has_correct_per_bin_scale(self):
  x=np.arange(4096)+.5;y=np.rint(3+100*np.exp(-.5*((x-626)/25)**2));hist=np.r_[0,y,0]
  fit=PeakWindow(626,[500,750],50).fit(hist)
  self.assertIsNotNone(fit);self.assertGreater(len(fit['curve']),20)
  top=max(fit['curve'],key=lambda p:p['model']);self.assertLess(abs(top['x']-626),3);self.assertLess(abs(top['model']-103),10)
  with tempfile.TemporaryDirectory()as d:
   folder=Path(d);publish(folder,dict(label='reference',elapsed_s=20,target_net=8000),hist,fit)
   result=view(folder);self.assertTrue(result['available']);self.assertIn('residual',result['roi'][0]);self.assertEqual(result['fit']['centroid'],fit['centroid'])
   self.assertEqual(result['bounds'],[500,750]);self.assertTrue(result['spectrum'])
 def test_missing_and_new_shape_phase_do_not_display_an_old_energy_fit(self):
  with tempfile.TemporaryDirectory()as d:
   folder=Path(d);self.assertFalse(view(folder)['available'])
   publish(folder,dict(label='trial_1'),[0,1,2,3,0],None,[1,3])
   (folder/'live-status.json').write_text(json.dumps(dict(label='trial_2 · sonda trapezio')))
   result=view(folder);self.assertFalse(result['available']);self.assertIsNone(result['fit'])
