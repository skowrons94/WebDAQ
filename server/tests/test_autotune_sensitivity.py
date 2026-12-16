
import sys
import unittest
if not sys.platform.startswith('linux'):
    raise unittest.SkipTest('Adaptive tuner process management requires Linux or WSL')

import json
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'tools/autotune'))
from sensitivity import analyze,combined,compatible_prior

def row(x,y,error=.005,valid=True):
 return dict(parameters=x,objective=y,error=error,valid=valid,label=str(x),fit=dict(centroid=1000,resolution_pct=y,resolution_err_pct=error))

class SensitivityTest(unittest.TestCase):
 def test_no_confounded_attribution(self):
  result=analyze([row([0,0],5),row([1,1],2)],['a','b'])
  self.assertTrue(all(r['status']=='uncertain' and r['pairs']==0 for r in result['parameters']))
 def test_sensitive_and_uncertain_noise(self):
  rows=[row([0,0],5),row([1,0],4),row([0,1],5),row([1,1],4)]
  result=analyze(rows,['a','b'])['parameters']
  self.assertEqual(result[0]['status'],'sensitive');self.assertEqual(result[0]['pairs'],2)
  noisy=analyze([row([0],5,.5),row([1],4.8,.5)],['a'])['parameters'][0]
  self.assertEqual(noisy['status'],'uncertain')
 def test_negligible_needs_precision_coverage_and_disjoint_pairs(self):
  rows=[row([i],5) for i in range(6)]
  self.assertEqual(analyze(rows,['a'],{'a':[0,5]})['parameters'][0]['status'],'negligible')
  self.assertEqual(analyze(rows,['a'],{'a':[0,100]})['parameters'][0]['status'],'uncertain')
  star=[row([0,0],5)]+[row([i,0],5)for i in [1,2]]
  self.assertEqual(analyze(star,['a','b'])['parameters'][0]['pairs'],1)
 def test_invalid_missing_error_and_fixed_context_excluded(self):
  rows=[row([0],5),row([1],4,valid=False),row([2],3,error=0)]
  self.assertEqual(analyze(rows,['a'])['parameters'][0]['pairs'],0)
  a=row([0],5);b=row([1],4);a['_fixed']={'gain':1};b['_fixed']={'gain':2}
  self.assertEqual(analyze([a,b],['a'])['parameters'][0]['pairs'],0)
 def test_prior_only_used_when_current_uncertain_never_freezes(self):
  prior=dict(source='old',parameters=[dict(id='a',status='negligible',priority=.3)])
  r=combined([row([0],5)],['a'],{'a':[0,5]},prior)['parameters'][0]
  self.assertEqual(r['priority'],.3);self.assertEqual(r['prior_source'],'old');self.assertGreater(r['priority'],0)
 def test_history_target_config_and_fresh_reference_guards(self):
  with tempfile.TemporaryDirectory() as d:
   p=Path(d)/'agent-20260101-000000';p.mkdir();initial={'r':{'value_dec':1}};bounds={'a':[0,5]};ref=row([0],5)
   files={'summary.json':{},'target.json':{'board':'2','channel':4},'optimizer-context.json':dict(mode='energy',parameter_names=['a'],search_bounds=bounds),'initial-config.json':initial,'observations.json':[{**ref,'label':'reference'},row([1],5)]}
   for name,value in files.items():(p/name).write_text(json.dumps(value))
   args=(d,Path(d)/'current',initial,['a'],bounds,ref)
   self.assertIsNotNone(compatible_prior(*args,dict(board='2',channel=4),'energy'))
   self.assertIsNone(compatible_prior(*args,dict(board='2',channel=3),'energy'))
   args2=(d,Path(d)/'current',{'r':{'value_dec':2}},['a'],bounds,ref)
   self.assertIsNone(compatible_prior(*args2,dict(board='2',channel=4),'energy'))
   args3=(d,Path(d)/'current',initial,['a'],bounds,row([0],9))
   self.assertIsNone(compatible_prior(*args3,dict(board='2',channel=4),'energy'))

class DiagnosticProposalTest(unittest.TestCase):
 def test_diagnostic_probes_only_one_legal_enabled_coordinate(self):
  import ast
  import numpy as np
  from parameter_space import ParameterSpace
  source=(Path(__file__).resolve().parents[2]/'tools/autotune/adaptive_agent.py').read_text()
  tree=ast.parse(source);node=next(n for n in tree.body if isinstance(n,ast.FunctionDef)and n.name=='diagnostic_candidate')
  initial={k:{'value_dec':v}for k,v in dict(reg_1180=13|(3<<12)|(5<<20),reg_115C=40,reg_1160=400,reg_1168=40,reg_1164=80,reg_1138=100,reg_8020=700).items()}
  space=ParameterSpace(initial);space.configure(dict(enabled=['reg_115C','reg_1168']))
  env=dict(np=np,space=space,lo=space.lo,hi=space.hi,names=space.names,observations=[],sensitivity_prior=None,sensitivity_bounds={n:[float(space.lo[j]),float(space.hi[j])]for j,n in enumerate(space.names)},sensitivity_analysis=combined,rng=np.random.default_rng(42),candidate=lambda best:(None,{}))
  exec(compile(ast.Module(body=[node],type_ignores=[]),'proposal','exec'),env)
  for _ in range(8):
   proposal,reason=env['diagnostic_candidate']({'parameters':space.origin.tolist()})
   self.assertTrue(space.legal(proposal));changed=np.flatnonzero(proposal!=space.origin)
   self.assertEqual(len(changed),1);self.assertIn(space.names[int(changed[0])],['reg_115C','reg_1168'])
   self.assertIn('sensitivity_parameter',reason)
