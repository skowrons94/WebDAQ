
import sys
import unittest
if not sys.platform.startswith('linux'):
    raise unittest.SkipTest('Adaptive tuner process management requires Linux or WSL')

import sys
from pathlib import Path
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'tools/autotune'))
from selection_policy import decision
class SelectionTest(unittest.TestCase):
 def test_small_valid_improvement_retained_without_significance(self):
  self.assertEqual(decision(dict(objective=9.7758,error=.2332),dict(valid=True,target_reached=True,objective=9.4469,error=.1582)),(True,False))
 def test_significant_improvement_separately_reported(self):
  self.assertEqual(decision(dict(objective=10,error=.1),dict(valid=True,objective=9,error=.1)),(True,True))
 def test_worse_equal_and_invalid_never_retained(self):
  ref=dict(objective=10,error=.1)
  for trial in [dict(valid=True,objective=10,error=.1),dict(valid=True,objective=11,error=.1),dict(valid=False,objective=8,error=.1),dict(valid=True,target_reached=False,objective=8,error=.1),dict(valid=True,objective=float('nan'),error=.1),None]:
   self.assertEqual(decision(ref,trial),(False,False))
