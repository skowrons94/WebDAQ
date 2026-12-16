
import sys
import unittest
if not sys.platform.startswith('linux'):
    raise unittest.SkipTest('Adaptive tuner process management requires Linux or WSL')

import sys
from pathlib import Path
import unittest
from unittest.mock import Mock
ROOT=Path(__file__).resolve().parents[2]/'tools/autotune';sys.path.insert(0,str(ROOT))
from acquisition_checks import stop_reason,write_settings

class AcquisitionGuardTest(unittest.TestCase):
 def test_low_energy_events_never_abort_reference(self):
  self.assertIsNone(stop_reason(dict(low=.95,edge=0,lost_rate=0,satu_rate=0),100000))
 def test_actual_losses_saturation_and_upper_edge_still_abort(self):
  self.assertIsNotNone(stop_reason(dict(lost_rate=1),10))
  self.assertIsNotNone(stop_reason(dict(satu_rate=1),10))
  self.assertIsNotNone(stop_reason(dict(edge=.02),1000))
 def test_structural_config_restores_saved_value_without_online_write(self):
  client=Mock();requests=[];expected={}
  def get(path,data):
   requests.append((path,data))
   if path.endswith('reg_8000')and data['online']:raise AssertionError('Structural write was requested online')
   return dict(saved=True,written=data['online'])
  client.get.side_effect=get
  write_settings(client,dict(reg_115C=105,reg_8000=0x1070104),expected,online=True)
  self.assertTrue(requests[0][1]['online']);self.assertFalse(requests[1][1]['online']);self.assertEqual(expected['reg_8000'],0x1070104)
 def test_failed_real_parameter_write_is_not_reported_as_applied(self):
  client=Mock();client.get.return_value=dict(saved=True,written=False,reason='disconnected')
  with self.assertRaisesRegex(RuntimeError,'not applied'):write_settings(client,{'reg_115C':105},{},online=True)

class ProbeModeTest(unittest.TestCase):
 def test_dual_trace_is_disabled_only_for_measurement(self):
  from acquisition_checks import single_trace_config
  original=0x1078904;tuning=single_trace_config(original)
  self.assertEqual(tuning,0x1078104)
  self.assertEqual(original^tuning,1<<11)
  self.assertEqual(single_trace_config(0x1070104),0x1070104)
