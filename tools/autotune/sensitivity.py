"""Conservative, within-session sensitivity from one-coordinate contrasts.
No pooled spectra, causal regression on confounded trials, or automatic freezing.
"""
import json
import math
from pathlib import Path

PARAMETERS = [
 ('reg_115C', 'Rise time'), ('reg_1160', 'Flat top'),
 ('reg_1168', 'Decay time'), ('reg_1164', 'Peaking time'),
 ('reg_116C', 'Trigger threshold'), ('smoothing_exp', 'Smoothing RC-CR²'),
 ('reg_1174', 'Trigger hold-off'), ('reg_1158', 'Input rise time'),
 ('peak_mean', 'Peak averaging'), ('baseline_mean', 'Baseline averaging')]
NOTE = ('Within-session comparisons changing one coordinate at a time. '
        'Intervals propagate measurement uncertainty at ±2 sigma; practical threshold: 0.10 percentage points. '
        'Negligible effects apply only to tested ranges; insufficient data does not establish insensitivity. '
        'Energy settings include automatic rescaling. Interactions and drift may require more measurements. '
        'Parameters are never automatically excluded.')

def load(path, default):
 try: return json.loads(Path(path).read_text())
 except (OSError, ValueError): return default

def finite(v):
 return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)

def analyze(observations, names, bounds=None, metric='objective', margin=.10):
 """Use disjoint contrasts to avoid counting the same reference repeatedly."""
 rows=[]
 for index, row in enumerate(observations):
  p=row.get('parameters',[])
  if not row.get('valid') or len(p)!=len(names) or not all(finite(v) for v in p): continue
  fit=row.get('fit') or {}
  y=row.get('objective') if metric=='objective' else fit.get('resolution_pct')
  e=row.get('error') if metric=='objective' else fit.get('resolution_err_pct')
  if not finite(y) or not finite(e) or e<=0: continue
  rows.append((index,row,p,float(y),float(e)))
 result=[]
 for j,name in enumerate(names):
  values=[r[2][j] for r in rows];tested=[min(values),max(values)] if values else None
  allowed=(bounds or {}).get(name,tested)
  span=allowed[1]-allowed[0] if allowed else 0
  contrasts=[]
  for n,a in enumerate(rows):
   for b in rows[n+1:]:
    if a[2][j]==b[2][j] or any(a[2][k]!=b[2][k] for k in range(len(names)) if k!=j): continue
    # Extra metadata may identify changes outside search coordinates.
    if a[1].get('_fixed')!=b[1].get('_fixed'):continue
    delta=b[3]-a[3];error=math.hypot(a[4],b[4]);dx=abs(a[2][j]-b[2][j])
    contrasts.append(dict(a=a[0],b=b[0],labels=[a[1].get('label',''),b[1].get('label','')],delta=delta,error=error,step=dx,lower=max(0,abs(delta)-2*error),upper=abs(delta)+2*error))
  # Prefer broad moves with precise measurements; never reuse an observation.
  used=set();independent=[]
  for c in sorted(contrasts,key=lambda c:(-c['step'],c['error'])):
   if c['a'] in used or c['b'] in used:continue
   independent.append(c);used.update([c['a'],c['b']])
  significant=[c for c in independent if c['lower']>margin]
  coverage=max((c['step']/span for c in independent),default=0) if span>0 else 0
  negligible=len(independent)>=3 and coverage>=.30 and all(c['upper']<margin for c in independent)
  state='sensitive' if len(significant)>=2 else 'possible' if significant else 'negligible' if negligible else 'uncertain'
  weight={'sensitive':1.5,'possible':1.25,'negligible':.30,'uncertain':1.0}[state]
  strongest=max(independent,key=lambda c:c['upper'],default=None)
  result.append(dict(id=name,name=dict(PARAMETERS).get(name,name),status=state,priority=weight,pairs=len(independent),significant_pairs=len(significant),tested_range=tested,coverage=coverage,effect=abs(strongest['delta']) if strongest else None,error=strongest['error'] if strongest else None,contrasts=independent))
 return dict(version=1,metric=metric,margin=margin,valid_measurements=len(rows),note=NOTE,parameters=result)

def session(folder):
 """Historical guided sessions use only explicit full configurations, never carry forward."""
 folder=Path(folder);context=load(folder/'optimizer-context.json',{})
 if (folder/'observations.json').exists() and context.get('parameter_names'):
  rows=load(folder/'observations.json',[]);names=context['parameter_names']
  return analyze(rows,names,context.get('search_bounds'),metric='objective')
 initial={k:v.get('value_dec') for k,v in load(folder/'initial-config.json',{}).items() if isinstance(v,dict)}
 rows=load(folder/'energy-observations.json',[]);names=[p[0] for p in PARAMETERS]
 converted=[]
 for row in rows:
  explicit=row.get('registers') or {}
  # Empty reference settings mean initial settings in guided engine.
  if not explicit and row.get('label') not in ('reference','energy-reference'):continue
  required={'reg_115C','reg_1160','reg_1168','reg_1164','reg_116C','reg_1154','reg_1174','reg_1158','reg_1180'}
  if explicit and not required.issubset(explicit):continue
  registers={**initial,**explicit};control=registers.get('reg_1180');smooth=registers.get('reg_1154')
  if not finite(control) or not finite(smooth) or smooth<=0:continue
  p={**registers,'smoothing_exp':math.log2(smooth),'peak_mean':(control>>12)&3,'baseline_mean':(control>>20)&7}
  if not all(name in p for name in names):continue
  fixed={k:v for k,v in registers.items() if k not in names and k!='reg_1154' and k!='reg_1180'}
  # Only SHF, peak mean and baseline window are coupled/search bits.
  fixed['control_other']=control & ~(63|(3<<12)|(7<<20))
  converted.append({**row,'parameters':[p[name] for name in names],'_fixed':fixed})
 return analyze(converted,names,metric='resolution')

def priorities(observations,names,bounds):
 return [r['priority'] for r in analyze(observations,names,bounds)['parameters']]

def figure(data):
 import matplotlib.pyplot as plt
 rows=data['parameters'];fig,ax=plt.subplots(figsize=(11.69,8.27),layout='constrained')
 colors={'sensitive':'#b45309','possible':'#ca8a04','negligible':'#15803d','uncertain':'#64748b'}
 labels={'sensitive':'sensitive','possible':'effect needs confirmation','negligible':'negligible in tested ranges','uncertain':'insufficient data'}
 for i,r in enumerate(rows):
  if r['effect'] is not None:ax.errorbar(r['effect'],i,xerr=2*r['error'],fmt='o',color=colors[r['status']],capsize=3)
 ax.set_yticks(range(len(rows)),[f"{r['name']} · {labels[r['status']]} · {r['pairs']} comparisons" for r in rows]);ax.invert_yaxis();ax.axvline(data['margin'],color='gray',linestyle='--');ax.set_xlabel('Absolute change · percentage points (±2σ; largest observed contrast)');ax.set_title('Local parameter sensitivity · '+data['metric']);ax.grid(axis='x',alpha=.2)
 fig.text(.01,.01,'Only single-coordinate comparisons. No measurable effect does not establish no effect. Parameters remain eligible for exploration.',fontsize=9)
 return fig

def compatible_prior(root,current,initial,names,bounds,reference,target,mode):
 """Reuse rankings only after a fresh reference and exact context checks."""
 for folder in sorted(Path(root).glob('agent-*'),reverse=True):
  if folder==Path(current) or not (folder/'summary.json').is_file():continue
  previous_target=load(folder/'target.json',{'board':'0','channel':1})
  if any(str(previous_target.get(k))!=str(target[k]) for k in ('board','channel')):continue
  context=load(folder/'optimizer-context.json',{})
  if context.get('parameter_names')!=names or context.get('mode')!=mode or context.get('search_bounds')!=bounds:continue
  old=load(folder/'initial-config.json',{})
  if {k:v.get('value_dec')for k,v in old.items() if isinstance(v,dict)}!={k:v.get('value_dec')for k,v in initial.items() if isinstance(v,dict)}:continue
  oldrows=load(folder/'observations.json',[]);ref=next((r for r in oldrows if r.get('label')=='reference'),{})
  f=reference.get('fit')or{};oldf=ref.get('fit')or{}
  if not ref.get('valid') or not all(finite(v) for v in [ref.get('objective'),ref.get('error'),reference.get('objective'),reference.get('error'),oldf.get('centroid'),f.get('centroid')]):continue
  if abs(f['centroid']/oldf['centroid']-1)>.02 or abs(reference['objective']-ref['objective'])>3*math.hypot(reference['error'],ref['error']):continue
  result=analyze(oldrows,names,bounds);result['source']=folder.name;return result
 return None

def combined(observations,names,bounds,prior=None):
 result=analyze(observations,names,bounds)
 for r in result['parameters']:
  old=next((p for p in (prior or {}).get('parameters',[]) if p['id']==r['id']),None)
  if r['status']=='uncertain' and old and old['status']!='uncertain':
   r['priority']=old['priority'];r['prior_status']=old['status'];r['prior_source']=prior['source']
 result['prior_source']=(prior or {}).get('source')
 return result
