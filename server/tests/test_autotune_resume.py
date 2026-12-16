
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
from resume_state import next_trial,import_history,origin
from parameter_space import ParameterSpace
from resume_checkpoint import prepare

class ResumeStateTest(unittest.TestCase):
 def space(self):
  values=dict(reg_1180=13|(3<<12),reg_115C=40,reg_1160=400,reg_1168=40,reg_1164=80,reg_1138=100,reg_8020=700)
  return ParameterSpace({k:{'value_dec':v}for k,v in values.items()})
 def test_trial_number_survives_repeated_resume(self):
  self.assertEqual(next_trial([{'label':'reference'},{'label':'memory_memory_trial_53'},{'label':'trial_54'}]),54)
 def test_history_preserves_valid_and_failed_observations_and_copies_measurements(self):
  space=self.space()
  with tempfile.TemporaryDirectory()as d:
   source=Path(d)/'source';destination=Path(d)/'new';source.mkdir();destination.mkdir()
   rows=[dict(label='reference',parameters=space.origin.tolist()),dict(label='trial_1',parameters=space.origin.tolist(),valid=False,objective=None),dict(label='trial_2',parameters=space.origin.tolist(),valid=True,objective=8,error=.2)]
   (source/'trial_2-hist.json').write_text('[0,1,2,0]')
   result=list(import_history(source,destination,rows,space))
   self.assertEqual(len(result),2);self.assertEqual(result[0]['label'],'memory_trial_1');self.assertEqual(result[1]['objective'],8);self.assertTrue((destination/'memory_trial_2-hist.json').exists())
   np.testing.assert_equal(result[1]['x'],space.encode(space.origin))
 def test_out_of_bounds_memory_is_rejected(self):
  space=self.space()
  with tempfile.TemporaryDirectory()as d:
   row=dict(label='trial_1',parameters=(space.hi+100).tolist())
   with self.assertRaises(ValueError):list(import_history(Path(d),Path(d),[row],space))
 def test_original_search_origin_is_preserved_instead_of_pause_point(self):
  with tempfile.TemporaryDirectory()as d:
   folder=Path(d);(folder/'initial-config.json').write_text('{"a":1}');(folder/'search-origin.json').write_text('{"a":2}')
   self.assertEqual(origin(folder),{'a':2})
 def test_frozen_checkpoint_prepares_remaining_trials_without_acquisition(self):
  with tempfile.TemporaryDirectory() as directory:
   folder=Path(directory)/'freeze-20261216-120000';(folder/'session').mkdir(parents=True)
   manifest=dict(board='2',channel=4,remaining_trials=97)
   target=dict(options=dict(kind='adaptive',auto_roi=True),search=dict(enabled=['reg_115C'],bounds={'reg_115C':[20,80]}))
   lock=dict(nominal_center=620,roi=[500,750])
   for name,value in [('checkpoint.json',manifest),('plan.json',dict(targets=[target])),('session/peak-lock.json',lock),('session/observations.json',[dict(label='reference',valid=True)])]:
    (folder/name).write_text(json.dumps(value))
   result,body=prepare(folder)
   self.assertEqual(result,manifest);self.assertFalse(body['auto_roi']);self.assertEqual(body['resume_checkpoint'],folder.name)
   self.assertEqual(body['trials'],97);self.assertEqual(body['roi'],lock['roi']);self.assertEqual(body['parameters'],[dict(id='reg_115C',low=200,high=800)])
 def test_queue_passes_resume_folder_to_controller(self):
  from queue_runner import command
  options=dict(kind='adaptive',resume_checkpoint='freeze-20261215-185313',peak=620,roi=[500,750],trials=97,reference_seconds=1200,trial_seconds=600,validation_seconds=2400,reference_net=8000,trial_net=6000,validation_net=16000)
  args=command(ROOT,dict(board='0',channel=1,options=options),Path('/tmp/config'))
  self.assertEqual(args[args.index('--resume-from')+1],str(ROOT/'checkpoints/freeze-20261215-185313/session'))
