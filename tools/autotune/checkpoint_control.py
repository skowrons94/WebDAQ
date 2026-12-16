"""Durable pause snapshots for managed single-target adaptive scans."""
import datetime
import hashlib
import json
from pathlib import Path
import re
import shutil
import time
import urllib.request

ID=re.compile(r'freeze-\d{8}-\d{6}(?:-[a-f0-9]{6})?')

def load(path,default=None):
 try:return json.loads(Path(path).read_text())
 except (OSError,ValueError):return default

def atomic(path,value):
 path=Path(path);temp=path.with_suffix('.tmp');temp.write_text(json.dumps(value,indent=2));temp.replace(path)

class LocalClient:
 def __init__(self,url,profile,token=None):
  self.url=url;self.token=token
  if token:return
  credentials=load(Path(profile)/'local_credentials.json');self.token=None
  reply=self.get('/login',{k:credentials[k]for k in ['username','password']});self.token=reply.get('token')or reply.get('access_token')
 def get(self,path,data=None):
  headers={'Content-Type':'application/json'}
  if self.token:headers['Authorization']='Bearer '+self.token
  request=urllib.request.Request(self.url+path,data=json.dumps(data).encode()if data is not None else None,headers=headers)
  with urllib.request.urlopen(request,timeout=20)as response:return json.load(response)

def freeze(root,client,job,stop,publish=lambda stage:None,clock=time):
 from target_schema import canonical_registers,physical_key
 from parameter_space import ParameterSpace
 from resume_state import next_trial
 root=Path(root);plan=load(root/'dashboard-runtime'/(job['id']+'.json'));targets=plan.get('targets',[])
 if len(targets)!=1 or plan.get('repeat',1)!=1 or targets[0]['options']['kind']!='adaptive':raise ValueError('Freezing supports one adaptive scan, not multiple targets or repeated queue cycles')
 target=targets[0];board=str(target['board']);channel=target['channel'];source=root/job['session']
 if not re.fullmatch(r'agent-\d{8}-\d{6}',source.name)or not source.is_dir():raise ValueError('Session to freeze is unavailable')
 registers=lambda:canonical_registers(client.get(f'/digitizer/{board}/registers'),channel)
 frozen=registers();initial=load(source/'initial-config.json');context=load(source/'optimizer-context.json');probe=load(source/'probe-mode.json',{'original':initial['reg_8000']['value_dec']})
 name='freeze-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S');folder=root/'checkpoints'/name
 if folder.exists():
  import uuid
  folder=folder.with_name(name+'-'+uuid.uuid4().hex[:6])
 folder.mkdir(parents=True)
 atomic(folder/'captured-registers.json',frozen);atomic(folder/'plan.json',plan);atomic(folder/'captured-live.json',load(source/'live-status.json',{}));atomic(folder/'checkpoint.json',dict(version=1,status='freezing',source_session=source.name,board=board,channel=channel,created_at=datetime.datetime.now().astimezone().isoformat()))
 publish('Stopping tuner and writing report');stop()
 for _ in range(90):
  state=client.get('/autotune/status');current_job=state.get('job')or{}
  if current_job.get('id')!=job['id']:raise RuntimeError('The scan changed while freezing')
  if not current_job.get('active')and not state.get('running'):break
  clock.sleep(1)
 else:raise RuntimeError('Stopping is still in progress; preliminary snapshot preserved; process was not forcibly terminated')
 publish('Saving parameters and observations')
 current=registers();conflicts=[];space=ParameterSpace(initial,len(context['parameter_names'])>4)
 for key in space.register_names:
  value=frozen[key]['value_dec'];now=current[key]['value_dec']
  if now not in [value,initial[key]['value_dec']]:conflicts.append(key);continue
  result=client.get(f'/digitizer/{board}/setting/'+physical_key(key,channel),{'value':value,'online':False})
  if not result.get('saved'):raise RuntimeError('Parameter was not saved: '+key)
 # Preserve the user's probe format rather than a temporary shape trace.
 if current['reg_8000']['value_dec'] in [frozen['reg_8000']['value_dec'],initial['reg_8000']['value_dec'],probe.get('original'),probe.get('during_tuning')]:
  result=client.get(f'/digitizer/{board}/setting/reg_8000',{'value':probe['original'],'online':False})
  if not result.get('saved'):raise RuntimeError('Probe format was not saved')
 else:conflicts.append('reg_8000')
 shutil.copytree(source,folder/'session');final=registers();atomic(folder/'frozen-registers.json',final)
 rows=load(folder/'session/observations.json',[]);atomic(folder/'session/observations.json',rows)
 completed=next_trial(rows);resume=load(source/'resume-info.json',{});offset=max(0,resume.get('next_trial',1)-1);total=offset+target['options']['trials']
 result=dict(version=1,status='paused',source_session=source.name,board=board,channel=channel,created_at=datetime.datetime.now().astimezone().isoformat(),observations=len(rows),completed_trials=completed,requested_trials=total,remaining_trials=max(0,total-completed),interrupted_label=load(folder/'captured-live.json',{}).get('label'),conflicts=conflicts,requires_fresh_reference=True,has_valid_reference=any(r.get('label')=='reference'and r.get('valid')for r in rows),model_rebuilt_from_observations=True,rng_snapshot_available=(folder/'session/optimizer-rng.json').exists())
 result['snapshot_hashes']={name:hashlib.sha256((folder/'session'/name).read_bytes()).hexdigest()for name in ['observations.json','initial-config.json','optimizer-context.json']}
 atomic(folder/'checkpoint.json',result);atomic(root/'checkpoints/latest.json',dict(checkpoint=folder.name));return folder.name,result

def check_frozen(folder,current):
 folder=Path(folder);manifest=load(folder/'checkpoint.json',{});frozen=load(folder/'frozen-registers.json',{})
 if manifest.get('status')!='paused' or not frozen:raise ValueError('Checkpoint is incomplete or cannot be resumed')
 for name,digest in manifest.get('snapshot_hashes',{}).items():
  if name not in ['observations.json','initial-config.json','optimizer-context.json']:raise ValueError('Invalid checkpoint filename')
  if hashlib.sha256((folder/'session'/name).read_bytes()).hexdigest()!=digest:raise ValueError('Checkpoint file changed: '+name)
 changed=[key for key,value in frozen.items()if key not in current or current[key].get('value_dec')!=value.get('value_dec')]
 if changed:raise ValueError('Parameters changed since freezing: '+', '.join(changed))
 return manifest
