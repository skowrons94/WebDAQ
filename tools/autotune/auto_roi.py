"""One-minute ROI initialization with fixed-line identity and explicit ambiguity rejection."""
import json
from pathlib import Path
import re
import subprocess
import time
import numpy as np
from locked_peak import PeakWindow
from spectrum_tracker import SpectrumTracker

def load(path,default):
 try:return json.loads(Path(path).read_text())
 except (OSError,ValueError):return default

def previous_anchor(root,current,board,channel,hint=None):
 for folder in sorted(Path(root).glob('agent-*'),reverse=True):
  if folder==Path(current) or not re.fullmatch(r'agent-\d{8}-\d{6}',folder.name):continue
  target=load(folder/'target.json',{'board':'0','channel':1})
  if str(target.get('board'))!=str(board) or target.get('channel')!=channel:continue
  summary=load(folder/'summary.json',{});row=summary.get('selected')or summary.get('reference')
  if not row or not row.get('valid') or not(row.get('fit')or{}).get('roi'):continue
  nominal=load(folder/'peak-lock.json',{}).get('nominal_center',row['fit']['centroid'])
  if hint is not None and abs(float(nominal)-hint)>.20*max(float(nominal),hint):continue
  hist=load(folder/(row['label']+'-hist.json'),None)
  if hist is not None:return folder,row['fit'],hist
 return None

def predict(hist,hint,anchor):
 if anchor is None:return float(hint),{'method':'nominal target, unchanged gain required','gain':1}
 folder,fit,reference=anchor;roi=fit['roi'];width=roi[1]-roi[0]
 window=PeakWindow(fit['centroid'],roi,min(width/3,fit['centroid']*.10))
 tracker=SpectrumTracker(window);tracker.set_reference(reference,fit);tracker.fit(hist)
 registrations=sorted(tracker.last_diagnostic.get('registrations',[]),key=lambda r:r['shape_correlation'],reverse=True)
 if not registrations:raise ValueError('No reliable match to the previous spectrum; specify the peak')
 top=registrations[0];second=registrations[1]['shape_correlation']if len(registrations)>1 else-1
 if top['shape_correlation']<.80 or top['local_correlation']<.75 or top['shape_correlation']-second<.15 or top['landmarks_supported']<top['landmarks_required']:
  raise ValueError('Ambiguous line identity relative to the previous session; no replacement peak selected')
 return fit['centroid']*top['gain'],dict(method='full-spectrum registration to prior selected line',session=Path(folder).name,**top)

def find_roi(hist,predicted,max_width=800,detect=None,fit_roi=None):
 y=np.asarray(hist,float)
 if len(y)<100 or np.any(~np.isfinite(y)) or np.any(y<0) or y.sum()<1000:raise ValueError('Preliminary spectrum is insufficient or invalid')
 if detect is None:
  raw=subprocess.check_output(['node',str(Path(__file__).parent/'shared-js/adapter.cjs')],input=json.dumps({'op':'peaks','histogram':y[1:-1].astype(int).tolist()}).encode(),timeout=20)
  peaks=json.loads(raw)
 else:peaks=detect(y)
 if fit_roi is None:fit_roi=lambda center,roi:PeakWindow(center,roi,(roi[1]-roi[0])/3).fit(y)
 candidates=[]
 for entry in peaks:
  peak=entry['candidate'];rough=entry.get('fit')or{};seed=rough.get('centroid',peak['x']);fwhm=rough.get('fwhm',peak['fwhm'])
  if not(1<seed<len(y)-2 and fwhm>0)or abs(seed-predicted)>max(.12*predicted,1.5*fwhm):continue
  for half in [1.25,1.5,1.75,2]:
   width=max(24,min(max_width,2*half*fwhm));roi=[max(1.,seed-width/2),min(float(len(y)-2),seed+width/2)]
   f=fit_roi(seed,roi)
   if not f or f.get('warning') or f.get('net',0)<400:continue
   if not .0005< f['fwhm']/f['centroid']<.30 or roi[1]-roi[0]<2.5*f['fwhm']:continue
   if abs(f['centroid']-predicted)>max(.12*predicted,1.5*f['fwhm']):continue
   candidates.append(f)
 if not candidates:raise ValueError('No reliable ROI for the selected line; inspect the saved preliminary spectrum')
 groups=[]
 for f in sorted(candidates,key=lambda f:abs(f['centroid']-predicted)):
  if not any(abs(f['centroid']-g['centroid'])<.5*max(f['fwhm'],g['fwhm'])for g in groups):groups.append(f)
 if len(groups)>1:raise ValueError('Multiple lines match the target; automatic ROI is ambiguous')
 # Among valid fits of the same line retain the broadest reliable background interval.
 chosen=max(candidates,key=lambda f:f['roi'][1]-f['roi'][0])
 return dict(center=chosen['centroid'],roi=chosen['roi'],fit=chosen,max_width=max_width,candidates_tested=len(candidates))

def acquire(client,start,stop,folder,seconds=60,clock=time):
 folder=Path(folder)
 try:
  start();base=np.asarray(client.get('/histograms/0/1/energy?raw=1')['fArray']);begin=clock.monotonic();delta=base*0
  while clock.monotonic()-begin<seconds:
   clock.sleep(min(2,max(.05,seconds-(clock.monotonic()-begin))))
   delta=np.asarray(client.get('/histograms/0/1/energy?raw=1')['fArray'])-base
   if np.any(delta<0):raise RuntimeError('Spectrum reset during ROI initialization')
   boards=client.get('/experiment/stats');board=next(b for b in boards if b['webdaq_id']=='0');rates=next((r for r in board['channels']if r['channel']==1),{})
   if board.get('failed')or rates.get('lost_rate',0)>0 or rates.get('satu_rate',0)>0:raise RuntimeError('Losses or saturation during the first minute')
   (folder/'live-status.json').write_text(json.dumps(dict(label='Primo minuto: ricerca ROI',phase='auto-roi',elapsed_s=clock.monotonic()-begin,target_seconds=seconds,events=int(delta.sum()))))
 finally:stop()
 (folder/'auto-roi-hist.json').write_text(json.dumps(delta.tolist()))
 return delta

def figure(folder,result):
 import matplotlib.pyplot as plt
 folder=Path(folder);h=np.asarray(load(folder/'auto-roi-hist.json',[]))[1:-1];x=np.arange(len(h))+.5
 fig,axs=plt.subplots(2,1,figsize=(11.69,8.27),layout='constrained');fig.suptitle('Automatic ROI · first acquisition minute')
 for ax in axs:
  ax.step(x,h,where='mid');ax.axvspan(*result['roi'],alpha=.15,color='orange');ax.axvline(result['center'],color='purple',linestyle='--');ax.set(xlabel='Energy channel',ylabel='Counts')
 axs[0].set_xlim(0,min(len(h),result['center']*3));axs[1].set_xlim(max(0,result['roi'][0]-100),result['roi'][1]+100)
 f=result['fit'];axs[1].set_title(f"Centroid {result['center']:.1f} · ROI {result['roi'][0]:.1f}–{result['roi'][1]:.1f} · χ²/ndf {f['chi2ndf']:.2f}")
 return fig
