"""Separate acquisitions of the real x724 FPGA trapezoid, never input traces."""
import time
import json
from pathlib import Path
import numpy as np
from pole_zero_scan import shape, summary

WEIGHT=.02
CAP=.30

def is_eligible(w):
 y=np.asarray(w,float)
 if len(y)<200:return False
 baseline=np.median(y[:80]);noise=max(.5,1.4826*np.median(np.abs(y[:80]-baseline)))
 return bool(np.max(np.abs(y-baseline))>=max(30,20*noise))

def assess(waves,rise,flat,rates):
 metrics=[];indices=[];eligible=0
 for i,w in enumerate(waves):
  y=np.asarray(w,float)
  if len(y)<200:continue
  eligible+=int(is_eligible(w))
  try:m=shape(w,rise,flat)
  except (ValueError,RuntimeError):m=None
  if m is not None:metrics.append(m);indices.append(i)
 result=dict(source='FPGA Trapezoid, trace 1 selector 3',traces=len(waves),eligible=eligible,usable=len(metrics),metrics=metrics,indices=indices)
 if metrics:result.update(summary(metrics))
 result['valid']=bool(len(metrics)>=15 and len(metrics)>=.75*max(eligible,1) and rates.get('lost_rate',0)==0 and rates.get('satu_rate',0)==0)
 result['reason']=None if result['valid'] else f"Trapezoid: {len(metrics)} interpretable waveforms out of {len(waves)}, {eligible} eligible by amplitude; requires at least 15 and 75% of eligible pulses, with no losses or saturation"
 return result

def penalty(result):
 if not result or not result.get('valid'):return None,None
 return min(CAP,WEIGHT*result['score']),WEIGHT*result['score_se']

def collect(client,put,start,stop,config,settings,folder,label,count=40,seconds=30,clock=time):
 """put/start/stop retain the owner's register ledger and run accounting."""
 probe=(config&~(3<<12))|(3<<12);waves=[];seen=set();folder=Path(folder);switched=False;eligible_count=0
 try:
  put({'reg_8000':probe});switched=True;start();begin=clock.monotonic()
  while eligible_count<count and len(waves)<500 and clock.monotonic()-begin<seconds:
   w=client.get('/waveforms/1/0/1?kind=good').get('fArray',[])[1:-1]
   key=tuple(w)
   if len(w)>100 and key not in seen:
    seen.add(key);waves.append(w);eligible_count+=int(is_eligible(w))
   (folder/'live-status.json').write_text(json.dumps(dict(label=label+' · probe trapezoid',phase='shape',elapsed_s=clock.monotonic()-begin,collected=len(waves),eligible_collected=eligible_count,target_traces=count)))
   clock.sleep(.15)
  boards=client.get('/experiment/stats');board=next(b for b in boards if b['webdaq_id']=='0')
  if board.get('failed'):raise RuntimeError('Hardware failure during trapezoid measurement')
  rates=next((r for r in board['channels']if r['channel']==1),{})
 finally:
  try:stop()
  finally:
   if switched:
    current=client.get('/digitizer/0/registers')['reg_8000']['value_dec']
    if current!=probe:raise RuntimeError('Manual probe configuration change: automatic restoration skipped')
    put({'reg_8000':config})
 result=assess(waves,settings['reg_115C'],settings['reg_1160'],rates)
 result.update(rise_samples=settings['reg_115C'],flat_samples=settings['reg_1160'],peaking_samples=settings['reg_1164'],peak_mean_samples=[1,4,16,64][(settings['reg_1180']>>12)&3])
 # Ragged arrays are padded with NaN, no pickle or synthetic waveform filling.
 samples=np.full((len(waves),max(map(len,waves),default=0)),np.nan)
 for i,w in enumerate(waves):samples[i,:len(w)]=w
 np.savez_compressed(folder/(label+'-shape-traces.npz'),samples=samples,sample_period_ns=10)
 return result

def plot(folder,label,result):
 import matplotlib.pyplot as plt
 folder=Path(folder);archive=folder/(label+'-shape-traces.npz')
 fig,axs=plt.subplots(2,1,figsize=(11.69,8.27),layout='constrained');fig.suptitle(label+' · actual FPGA trapezoid probe')
 if result.get('indices') and archive.exists():
  with np.load(archive)as data:w=data['samples'][result['indices'][0]]
  w=w[np.isfinite(w)];m=result['metrics'][0];x=np.arange(len(w))*.01;z=m['sign']*(w-m['baseline'])/m['height'];axs[0].plot(x,z,label='FPGA trapezoid / altezza')
  t=m['start'];k=result['rise_samples'];flat=result['flat_samples'];template=np.clip((np.arange(len(w))-t)/k,0,1)-np.clip((np.arange(len(w))-t-k-flat)/k,0,1);axs[0].plot(x,template,'--',label='Modello geometrico')
  for key,color in [('top','orange'),('tail','green')]:axs[0].axvspan(m[key][0]*.01,m[key][1]*.01,alpha=.15,color=color,label=key)
  peak=t+k+result['peaking_samples'];axs[0].axvline(peak*.01,color='purple',linestyle=':',label='Nominal peaking; alignment not established')
  axs[0].legend(fontsize=8);axs[0].set(xlabel='Time [µs]',ylabel='Normalized amplitude')
 else:axs[0].text(.1,.5,result.get('reason')or'Probe unavailable',transform=axs[0].transAxes,wrap=True)
 axs[1].axis('off');lines=[f"Waveform uniche: {result['traces']}; interpretabili: {result['usable']}; valide: {result['valid']}"]
 for key in ['tilt_pct','tail_pct','model_rmse_pct','overshoot_pct','undershoot_pct','score','score_se']:
  if key in result:lines.append(f"{key}: {result[key]:.3f}")
 lines+=['Metrics are normalized to pulse height; shape and energy use separate runs.','No common-event association to the energy photopeak is asserted.',f'Secondary penalty: min({CAP}, {WEIGHT} × shape score) percentage points.']
 axs[1].text(.02,.95,'\n'.join(lines),va='top',fontsize=11)
 return fig
