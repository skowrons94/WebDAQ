"""Resume the last frozen local tuner through its managed dashboard queue."""
import argparse
import json
from pathlib import Path
import sys
import re
from ui_parameters import PARAMETERS,display
from resume_state import origin

ROOT=Path(__file__).parent

def prepare(folder):
 manifest=json.loads((folder/'checkpoint.json').read_text());plan=json.loads((folder/'plan.json').read_text());target=plan['targets'][0];old=target['options'];lock=json.loads((folder/'session/peak-lock.json').read_text());defs={p['id']:p for p in PARAMETERS}
 if manifest.get('conflicts'):raise ValueError('Checkpoint contains manual parameter conflicts; inspect before resume')
 if len(plan['targets'])!=1 or old['kind']!='adaptive':raise ValueError('Only single-target adaptive checkpoints are supported')
 remaining=manifest['remaining_trials']
 if remaining<0:raise ValueError('Invalid number of remaining trials')
 rows=json.loads((folder/'session/observations.json').read_text())
 has_reference=any(r.get('label')=='reference'and r.get('valid')for r in rows)
 body={**old,'board':manifest['board'],'channel':manifest['channel'],'resume_checkpoint':folder.name if has_reference else None,'auto_roi':False if has_reference else old.get('auto_roi',False),'trials':remaining,'peak':lock['nominal_center'],'roi':lock['roi'],
       'parameters':[dict(id=k,low=display(defs[k],target['search']['bounds'][k][0]),high=display(defs[k],target['search']['bounds'][k][1]))for k in target['search']['enabled']]}
 return manifest,body

def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('checkpoint',nargs='?');p.add_argument('--check',action='store_true');args=p.parse_args()
 name=args.checkpoint or json.loads((ROOT/'checkpoints/latest.json').read_text())['checkpoint']
 if not re.fullmatch(r'freeze-\d{8}-\d{6}(?:-[a-f0-9]{6})?',name):raise SystemExit('Invalid checkpoint ID')
 folder=ROOT/'checkpoints'/name;manifest,body=prepare(folder)
 if args.check:
  print(json.dumps({'checkpoint':name,'observations_saved':manifest['observations'],'next_trial':manifest['completed_trials']+1,'remaining_trials':body['trials'],'fresh_reference_required':True,'board':body['board'],'channel':body['channel']},indent=2));return
 from measure import Client
 from target_schema import canonical_registers
 c=Client();status=c.get('/autotune/status');job=status.get('job')or{}
 if status.get('running')or job.get('active')or status.get('external_busy'):raise SystemExit('Run or tuner already active; no resume started')
 current=canonical_registers(c.get(f"/digitizer/{body['board']}/registers"),body['channel']);frozen=json.loads((folder/'frozen-registers.json').read_text())
 changed=[key for key,value in frozen.items()if key in current and current[key].get('value_dec')!=value.get('value_dec')]
 if changed:raise SystemExit('Configuration changed since freeze; no resume started: '+', '.join(changed))
 result=c.get('/autotune/start',body);print(json.dumps({'active':result.get('active'),'job':result.get('id'),'checkpoint':name,'next_trial':manifest['completed_trials']+1,'remaining_trials':body['trials']},indent=2))

if __name__=='__main__':main()
