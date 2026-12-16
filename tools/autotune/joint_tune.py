"""Joint x724 target-specific shape/readout tuning with independent shape and energy checks."""
import argparse,csv,datetime,fcntl,html,json,math,signal,time,traceback,os
from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
from targeting import TargetClient as Client
from target_schema import target_info,physical_key
from pole_zero_scan import shape,summary
from locked_peak import PeakWindow
from spectrum_tracker import SpectrumTracker
from live_fit import publish as publish_live_fit
from acquisition_checks import single_trace_config

BASE=Path(__file__).parent

def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--peak',type=float,default=3130);p.add_argument('--roi',nargs=2,type=float,default=[2750,3550]);p.add_argument('--net',type=int,default=1200);p.add_argument('--energy-seconds',type=int,default=900);p.add_argument('--target-file',type=Path);p.add_argument('--resume-shape',type=Path);p.add_argument('--profiles',action='store_true');p.add_argument('--reference-from',type=Path);p.add_argument('--board',default='0');p.add_argument('--channel',type=int,default=1);a=p.parse_args()
 signal.signal(signal.SIGTERM,lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
 lock=os.fdopen(os.dup(int(os.environ['LUNADAQ_TUNER_LOCK_FD'])),'a+')if os.environ.get('LUNADAQ_TUNER_LOCK_FD')else(BASE/'agent.lock').open('a+')
 try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
 except BlockingIOError:raise SystemExit('Another optimizer is active')
 c=Client(board=a.board,channel=a.channel)
 if c.get('/experiment/get_run_status'):raise SystemExit('Run active: no concurrent tuning permitted')
 initial=c.get('/digitizer/0/registers');iv={k:v['value_dec']for k,v in initial.items()};expected=dict(iv);original_cfg=iv['reg_8000'];cfg=single_trace_config(original_cfg);ctrl=iv['reg_1180'];run=c.get('/experiment/get_run_number');oldsave=c.get('/experiment/get_save_data');selected={};done=False;rows=[];energy=[];out=BASE/('joint-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S'));out.mkdir()
 (out/'target.json').write_text(json.dumps(target_info(a.board,a.channel),indent=2))
 if os.environ.get('LUNADAQ_TUNER_SESSION_FILE'):Path(os.environ['LUNADAQ_TUNER_SESSION_FILE']).write_text(str(out))
 (out/'initial-config.json').write_text(json.dumps(initial,indent=2));print('SESSION',out,flush=True)
 window=PeakWindow(a.peak,a.roi,min(150,(a.roi[1]-a.roi[0])/3));tracker=SpectrumTracker(window,max_roi_width=a.roi[1]-a.roi[0]);mutable=['reg_115C','reg_1160','reg_1168','reg_1164','reg_1180','reg_1174','reg_1158','reg_1154','reg_116C']
 def put(key,value,online=False):
  r=c.get('/digitizer/0/setting/'+key,{'value':int(value),'online':online});assert r['saved']and(not online or r['written']),r;expected[key]=int(value)
 def stop():
  if c.get('/experiment/get_run_status'):c.get('/experiment/stop_run',{})
 def apply(settings,probe):
  nonlocal run
  stop();current=c.get('/digitizer/0/registers')
  changed=[key for key in mutable+['reg_8000'] if current[key]['value_dec']!=expected[key]]
  if changed:raise RuntimeError('External register change: '+str(changed))
  for key in mutable:put(key,settings.get(key,iv[key]))
  put('reg_8000',(cfg&~(3<<12))|(probe<<12));run+=1;c.get('/experiment/set_run_number',{'value':run});c.get('/experiment/start_run',{});time.sleep(1)
 def rates():
  b=next(b for b in c.get('/experiment/stats')if b['webdaq_id']=='0');assert not b['failed'],'Hardware connection failed'
  return next((v for v in b['channels']if v['channel']==1),{})
 def settings(k,flat,tau,readout=False):
  # Rescale with k*M to keep the energy gain within about a factor of two.
  shift=int(np.clip((ctrl&63)+round(np.log2(k*tau/(iv['reg_115C']*iv['reg_1168']))),0,63));control=(ctrl&~63)|shift;peak=min(flat-10,max(40,int(.6*flat)))
  if readout:control=(control&~((3<<12)|(7<<20)))|(3<<12)|(5<<20)
  return dict(reg_115C=int(k),reg_1160=int(flat),reg_1168=int(tau),reg_1164=int(peak),reg_1180=control)
 def snapshot(label):
  # Read AFTER stop: cached traces cannot change between requests. Source
  # provides no event ID, so common-event association is not asserted.
  snap={}
  for name in ['1','2','probe1','probe2']:
   try:snap[name]=c.get('/waveforms/'+name+'/0/1')
   except Exception as e:snap[name]={'error':str(e)}
  (out/(label+'-probes.json')).write_text(json.dumps(snap));return snap
 def publish(pdf=False):
  (out/'shape-observations.json').write_text(json.dumps(rows,indent=2));(out/'energy-observations.json').write_text(json.dumps(energy,indent=2));make_report(out,rows,energy,pdf)
 def measure_shape(label,s,count=40,seconds=25):
  apply(s,3);ww=[];seen=set();start=time.monotonic();last_live=0
  (out/'live-status.json').write_text(json.dumps(dict(phase=label,elapsed_s=0,kind='shape',collected=0,target_traces=count)))
  while len(ww)<count and time.monotonic()-start<seconds:
   raw=c.get('/waveforms/1/0/1?kind=good');w=raw.get('fArray',[])[1:-1];key=hash(tuple(w))
   if len(w)>100 and key not in seen:seen.add(key);ww.append(w)
   if time.monotonic()-start-last_live>=1:
    last_live=time.monotonic()-start;(out/'live-status.json').write_text(json.dumps(dict(phase=label,elapsed_s=last_live,kind='shape',collected=len(ww),target_traces=count)))
   time.sleep(.10)
  rate=rates();stop();snap=snapshot(label);np.savez_compressed(out/(label+'.npz'),samples=np.array(ww),sample_period_ns=10)
  metrics=[];indices=[];eligible=0;k=s.get('reg_115C',iv['reg_115C']);flat=s.get('reg_1160',iv['reg_1160'])
  for i,w in enumerate(ww):
   y=np.asarray(w,float);b=np.median(y[:80]);noise=max(.5,1.4826*np.median(np.abs(y[:80]-b)));eligible+=int(np.max(np.abs(y-b))>=max(30,20*noise))
   try:m=shape(w,k,flat)
   except(ValueError,RuntimeError):m=None
   if m is not None:metrics.append(m);indices.append(i)
  r=dict(label=label,registers={key:s.get(key,iv[key])for key in mutable},rise_samples=k,flat_samples=flat,tau_samples=s.get('reg_1168',iv['reg_1168']),traces=len(ww),eligible=eligible,usable=len(metrics),metrics=metrics,indices=indices,rates=rate)
  if metrics:r.update(summary(metrics))
  r['valid']=bool(len(metrics)>=15 and len(metrics)>=.75*max(eligible,1) and rate.get('lost_rate',0)==0 and rate.get('satu_rate',0)==0)
  r['shape_ok']=bool(r['valid']and abs(r['tilt_pct'])<3 and abs(r['tail_pct'])<2 and r['overshoot_pct']<5 and r['undershoot_pct']<5 and r['model_rmse_pct']<8)
  rows.append(r);print('SHAPE',json.dumps({key:v for key,v in r.items()if key not in ['metrics','indices','registers']}),flush=True);publish();return r
 def measure_energy(label,s,target,seconds):
  apply(s,0);h0=np.asarray(c.get('/histograms/0/1/energy?raw=1')['fArray']);start=time.monotonic();f=None;history=[];last_print=0
  while time.monotonic()-start<seconds:
   time.sleep(8);h=np.asarray(c.get('/histograms/0/1/energy?raw=1')['fArray'])-h0;assert np.all(h>=0),'Histogram reset';rt=rates();history.append(rt)
   if rt.get('lost_rate',0)>0 or rt.get('satu_rate',0)>0:raise RuntimeError('Lost or saturated events in energy validation')
   f=tracker.fit(h);elapsed=time.monotonic()-start
   live=dict(phase=label,elapsed_s=elapsed,fit=f,tracking=tracker.last_diagnostic,rates=rt,target_net=target)
   publish_live_fit(out,live,h,f,window.roi)
   if elapsed-last_print>=30:
    print('ENERGY_PROGRESS',json.dumps(dict(label=label,elapsed_s=round(elapsed),centroid=f.get('centroid')if f else None,net=f.get('net')if f else None,warning=f.get('warning')if f else None,tracking=tracker.last_diagnostic.get('reason'))),flush=True);last_print=elapsed
   if tracker.accepted(f)and f['net']>=target and elapsed>=60:break
  stop();elapsed=time.monotonic()-start;snap=snapshot(label);w=snap.get('1',{}).get('fArray',[])[1:-1];clipped=bool(w and(min(w)<=0 or max(w)>=16383));event_count=float(h.sum());pileup=float(np.mean([q.get('pileup_rate',0)for q in history]));event_rate=event_count/max(elapsed,1);valid=bool(tracker.accepted(f)and f['net']>=target and not clipped and pileup/max(event_rate,1)<.1)
  r=dict(label=label,registers=s,fit=f,valid=valid,elapsed_s=elapsed,events=int(event_count),peak_net_rate=f['net']/elapsed if f else None,pileup_pct=100*pileup/max(event_rate,1),clipped=clipped,tracking=tracker.last_diagnostic)
  (out/(label+'-hist.json')).write_text(json.dumps(h.tolist()));energy.append(r);print('ENERGY',json.dumps(r),flush=True);publish();return r,h
 try:
  c.get('/experiment/set_save_data',{'value':False})
  if a.resume_shape:
   seed=json.loads((a.resume_shape/'shape-seed.json').read_text())
   assert all(iv[key]==seed['initial'][key]for key in mutable),'Configuration changed since shape scan; acquire a new shape reference'
   baseline=seed['reference'];valshape=seed['validation'];s=seed['registers'];shape_better=bool(baseline['valid']and valshape['shape_ok']and valshape['score']+2*math.hypot(baseline['score_se'],valshape['score_se'])<baseline['score'])
   import shutil
   for row in [baseline,valshape]:
    shutil.copy2(a.resume_shape/(row['label']+'.npz'),out/(row['label']+'.npz'));rows.append(row)
   print('SHAPE_REUSED',a.resume_shape,flush=True);publish()
   if time.time()-(a.resume_shape/'shape-seed.json').stat().st_mtime>600:
    # Recheck after a pause: unchanged registers do not guarantee unchanged input.
    baseline=measure_shape('shape-reference-current',{},count=100,seconds=40)
    valshape=measure_shape('shape-validation-current',s,count=160,seconds=55)
    shape_better=bool(baseline['valid']and valshape['shape_ok']and valshape['score']+2*math.hypot(baseline['score_se'],valshape['score_se'])<baseline['score'])
    if not valshape['shape_ok']:raise RuntimeError('Fresh shape validation invalid; original parameters restored')
  else:
   baseline=measure_shape('shape-reference',{},count=100,seconds=40)
   candidates=[]
   for k in sorted(set(max(1,min(1023,round(iv['reg_115C']*f)))for f in [.5,.75,1,4/3,11/6])):
    for tau in sorted(set(max(1,min(65535,round(iv['reg_1168']*f)))for f in [.875,1,1.125])):
     if k+iv['reg_1160']>1500 or 2*k+iv['reg_1160']+2*iv['reg_1138']+180>2*iv['reg_8020']:continue
     s=settings(k,iv['reg_1160'],tau);r=measure_shape(f'shape-k{k}-t{tau}',s)
     if r['shape_ok']:candidates.append(r)
   if not candidates:raise RuntimeError('No acceptable complete trapezoid in the joint rise/decay search')
   best=min(candidates,key=lambda r:r['score'])
   for flat in sorted(set(max(160,min(1023,round(iv['reg_1160']*f)))for f in [.6,1,1.5,2])):
    if best['rise_samples']+flat>1500 or 2*best['rise_samples']+flat+2*iv['reg_1138']+180>2*iv['reg_8020']:continue
    s=settings(best['rise_samples'],flat,best['tau_samples']);r=measure_shape(f'shape-flat{flat}',s)
    if r['shape_ok']:candidates.append(r)
   best=min(candidates,key=lambda r:r['score']);s=settings(best['rise_samples'],best['flat_samples'],best['tau_samples'],readout=True)
   valshape=measure_shape('shape-validation',s,count=160,seconds=55)
   shape_better=bool(baseline['valid']and valshape['shape_ok']and valshape['score']+2*math.hypot(baseline['score_se'],valshape['score_se'])<baseline['score'])
   if not valshape['shape_ok']:raise RuntimeError('Joint shape validation invalid; restoring original parameters')
  (out/'shape-seed.json').write_text(json.dumps(dict(registers=s,reference=baseline,validation=valshape,initial=iv),indent=2))
  if a.target_file:
   if not a.target_file.exists():
    (out/'pending-energy.json').write_text(json.dumps({'reason':'Confirm the energy target before proceeding; its gain may have changed.'},indent=2))
    raise RuntimeError('Shape scan complete; energy target awaits user clarification. Candidate saved in shape-seed.json; original configuration restored.')
   target=json.loads(a.target_file.read_text());window=PeakWindow(target['peak'],target['roi'],target.get('tolerance',150));tracker=SpectrumTracker(window,max_roi_width=target['roi'][1]-target['roi'][0])
  # Reference before candidate energy: same current target and original settings.
  if a.reference_from:
   previous=json.loads((a.reference_from/'initial-config.json').read_text());assert all(previous[key]['value_dec']==iv[key]for key in mutable),'Reference registers changed'
   assert time.time()-(a.reference_from/'energy-reference-hist.json').stat().st_mtime<900,'Reference too old'
   ref=next(r for r in json.loads((a.reference_from/'energy-observations.json').read_text())if r['label']=='energy-reference');assert ref['valid']
   assert ref['fit']['roi']==window.roi,'Reference ROI changed'
   import shutil
   shutil.copy2(a.reference_from/'energy-reference-hist.json',out/'energy-reference-hist.json');href=json.loads((out/'energy-reference-hist.json').read_text());energy.append(ref);publish()
  else:ref,href=measure_energy('energy-reference',{},a.net,a.energy_seconds)
  if not ref['valid']:raise RuntimeError('Reference energy line/statistics rejected; inspect live-status.json.')
  tracker.set_reference(href,ref['fit'])
  if a.profiles:
   tested=[]
   def profile(k,flat=None,tau=None,mean=2,bmean=4,peak=None):
    flat=flat or max(160,min(1023,round(iv['reg_1160']*.6)));tau=tau or iv['reg_1168'];peak=peak or max(64,round(flat*.5))
    z=settings(k,flat,tau);z['reg_1164']=peak;z['reg_1180']=(z['reg_1180']&~((3<<12)|(7<<20)))|(mean<<12)|(bmean<<20);return z
   def evaluate(label,z):
    sr=measure_shape(label+'-shape',z,count=50,seconds=25)
    if not sr['shape_ok']:return
    er,_=measure_energy(label,z,a.net,a.energy_seconds)
    if er['valid']:tested.append((er['fit']['resolution_pct']+.05*er['pileup_pct'],z,sr,er))
   for k in sorted(set(max(1,min(1023,round(iv['reg_115C']*f)))for f in [.75,1,4/3])):
    if 2*k+max(160,round(iv['reg_1160']*.6))+2*iv['reg_1138']+180<=2*iv['reg_8020']:evaluate('profile-k'+str(k),profile(k))
   if not tested:raise RuntimeError('No valid intermediate profile')
   current=min(tested,key=lambda v:v[0]);kk=current[1]['reg_115C']
   evaluate('profile-long-mean',profile(kk,mean=3,bmean=5))
   evaluate('profile-early-read',profile(kk,mean=1,bmean=3,peak=max(16,round(max(160,iv['reg_1160']*.6)*.25))))
   best=min(tested,key=lambda v:v[0]);s=best[1]
   valshape=measure_shape('shape-final-validation',s,count=160,seconds=55)
   shape_better=bool(valshape['shape_ok']and valshape['score']+2*math.hypot(baseline['score_se'],valshape['score_se'])<baseline['score'])
   if not valshape['shape_ok']:raise RuntimeError('Intermediate profile shape invalid')
   # A fresh reference limits drift and removes dependence on the short screening fit.
   ref_final,_=measure_energy('energy-reference-final',{},6000,max(1200,a.energy_seconds))
   if not ref_final['valid']:raise RuntimeError('Closing reference invalid')
   ref=ref_final
   validation,_=measure_energy('energy-validation',s,6000,max(1200,a.energy_seconds))
  else:
   test,_=measure_energy('energy-candidate',s,a.net,a.energy_seconds)
   if not test['valid']:raise RuntimeError('Candidate shape improved but energy validation failed')
   validation,_=measure_energy('energy-validation',s,max(1600,a.net),max(1200,a.energy_seconds))
  rf=ref['fit'];vf=validation.get('fit')or{};err=math.hypot(rf['resolution_err_pct'],vf.get('resolution_err_pct',math.inf));rate_err=math.hypot(math.sqrt(rf['net'])/ref['elapsed_s'],math.sqrt(vf.get('net',0))/validation['elapsed_s']);eff_ok=not(validation['peak_net_rate']<.85*ref['peak_net_rate']and ref['peak_net_rate']-validation['peak_net_rate']>3*rate_err)
  reference_score=rf['resolution_pct']+.05*ref['pileup_pct'];validation_score=vf.get('resolution_pct',math.inf)+.05*validation['pileup_pct']
  balanced_ok=bool(validation_score<reference_score)
  retain=bool(validation['valid']and eff_ok and balanced_ok)
  if retain:selected=s
  result=dict(complete=True,retained=retain,selection_policy='best-valid-score',shape_improvement_confirmed=shape_better,energy_improvement_confirmed=bool(retain and vf['resolution_pct']+2*err<rf['resolution_pct']),profiles_search=a.profiles,energy_not_significantly_worse=bool(vf.get('resolution_pct',math.inf)<=rf['resolution_pct']+2*err),peak_efficiency_ok=eff_ok,reference_balanced_score=reference_score,validation_balanced_score=validation_score,balanced_score_ok=balanced_ok,applied={key:selected.get(key,iv[key])for key in mutable},reference_shape=baseline,validation_shape=valshape,reference_energy=ref,validation_energy=validation,run_active=False)
  (out/'summary.json').write_text(json.dumps(result,indent=2));done=True;print('RESULT',json.dumps({key:v for key,v in result.items()if key not in ['reference_shape','validation_shape','reference_energy','validation_energy']}),flush=True)
 except BaseException as e:
  (out/'failure.json').write_text(json.dumps(dict(error=str(e),type=type(e).__name__),indent=2));print('FAILED',str(e),flush=True);raise
 finally:
  stop();current=c.get('/digitizer/0/registers')
  for key in mutable:
   if current[key]['value_dec']==expected[key]:put(key,selected.get(key,iv[key])if done else iv[key],True)
  if current['reg_8000']['value_dec']==expected['reg_8000']:put('reg_8000',original_cfg)
  c.get('/experiment/set_save_data',{'value':oldsave});c.get('/experiment/set_run_number',{'value':run+1});(out/'final-config.json').write_text(json.dumps(c.get('/digitizer/0/registers'),indent=2));publish(pdf=True);print('REPORT',out/'report.pdf',flush=True)

def make_report(out,rows,energy,pdf=False):
 initial=json.loads((out/'initial-config.json').read_text());result=json.loads((out/'summary.json').read_text())if(out/'summary.json').exists()else{};failure=json.loads((out/'failure.json').read_text())if(out/'failure.json').exists()else{};images=[];target= json.loads((out/'target.json').read_text())if(out/'target.json').exists()else dict(board='0',channel=1);target_title=f"B{target['board']} / Ch{target['channel']}"
 fig,axs=plt.subplots(2,2,figsize=(11.69,8.27),layout='constrained');fig.suptitle('Joint optimization '+target_title+' · '+out.name)
 for ax,key,title in zip(axs.flat,['score','overshoot_pct','undershoot_pct','model_rmse_pct'],['Overall shape error','Overshoot [%]','Undershoot [%]','Ideal trapezoid RMS [%]']):
  ax.plot([r.get(key,np.nan)for r in rows],'.-');ax.set(xlabel='Shape trial',ylabel=title);ax.grid(alpha=.2)
 fig.savefig(out/'overview.png',dpi=130);plt.close(fig);images.append('overview.png');images.extend(name for name in ['final-results.png','final-comparison.png','screening.png','shape-comparison.png','candidate-settings.png','baseline-line-diagnostic.png']if(out/name).exists())
 for r in rows:
  name=r['label']+'.png';file=out/name;images.append(name)
  if file.exists():continue
  k=r['rise_samples'];flat=r['flat_samples'];ww=np.load(out/(r['label']+'.npz'))['samples'];fig,axs=plt.subplots(2,1,figsize=(11.69,8.27));fig.subplots_adjust(bottom=.22,hspace=.35);fig.suptitle(f"{r['label']} · rise {k*10} ns · flat {flat*10} ns · decay {r['tau_samples']*10} ns")
  if r['metrics']:
   near=int(np.argmin([abs(m['score']-r['score'])for m in r['metrics']]));m=r['metrics'][near];w=ww[r['indices'][near]];axs[0].plot(np.arange(len(w))*.01,w,lw=.8);axs[0].axvspan(m['top'][0]*.01,m['top'][1]*.01,color='gold',alpha=.2,label='Evaluated flat top');axs[0].axvspan(m['tail'][0]*.01,m['tail'][1]*.01,color='green',alpha=.2,label='Tail residual');axs[0].legend(fontsize=8);axs[0].set(xlabel='Time in record [µs]',ylabel='FPGA trapezoid probe codes')
   xx=np.arange(-80,2*k+flat+160)
   for i,m in zip(r['indices'][:30],r['metrics'][:30]):
    y=m['sign']*(ww[i]-m['baseline'])/m['height'];axs[1].plot(xx*.01,np.interp(xx+m['start'],np.arange(len(y)),y),alpha=.2,color='tab:blue',lw=.6)
   ideal=np.clip(xx/k,0,1)-np.clip((xx-k-flat)/k,0,1);axs[1].plot(xx*.01,ideal,'k--',label='Ideal trapezoid');axs[1].legend();axs[1].set(xlabel='Time from fit-estimated leading edge [µs]',ylabel='Normalized amplitude')
  elif len(ww):
   for w in ww[:8]:axs[0].plot(np.arange(len(w))*.01,w,alpha=.5,lw=.6)
   axs[1].text(.1,.5,'No valid shape',transform=axs[1].transAxes)
  text=' · '.join(f"{key}: {r.get(key,'n/a')}"for key in ['usable','score','tilt_pct','tail_pct','overshoot_pct','undershoot_pct']);fig.text(.04,.11,text[:180],fontsize=8)
  fig.text(.04,.03,'Actual FPGA waveforms; alignment is estimated by fitting the leading edge, not by pretrigger timing.\nSeparate events are normalized for shape comparison. Probe scale is independent; settings are stored in JSON/CSV.\nThe score includes overshoot and undershoot, not just flat-top tilt.',fontsize=9);fig.savefig(file,dpi=130);plt.close(fig)
 for r in energy:
  name=r['label']+'.png';images.append(name);file=out/name
  if file.exists():continue
  h=np.asarray(json.loads((out/(r['label']+'-hist.json')).read_text()))[1:-1];fig,axs=plt.subplots(2,1,figsize=(11.69,8.27));fig.subplots_adjust(bottom=.16,hspace=.35);fig.suptitle(r['label']);axs[0].step(np.arange(len(h)//16)*16,h[:len(h)//16*16].reshape(-1,16).sum(1),where='post');axs[0].set_yscale('symlog',linthresh=1);axs[0].set(xlabel='Energy channel',ylabel='Counts / 16 bin')
  f=r.get('fit')or{};roi=f.get('roi',[2750,3550]);lo=max(0,int(roi[0]));hi=min(len(h),int(roi[1]));axs[1].step(np.arange(lo,hi),h[lo:hi],where='post');axs[1].set(xlabel='Energy channel',ylabel='Counts',title='Tracked peak relative to reference spectrum')
  if f:
   axs[1].axvline(f['centroid'],color='red');fig.text(.06,.04,f"Centroid {f['centroid']:.2f} · R {f['resolution_pct']:.3f} ± {f['resolution_err_pct']:.3f}% · net counts {f['net']:.0f} · {r['elapsed_s']:.1f} s",fontsize=11)
  fig.savefig(file,dpi=130);plt.close(fig)
 with(out/'parameters.csv').open('w',newline='')as f:
  w=csv.writer(f);w.writerow(['phase','label','register','initial','applied'])
  for phase,data in [('shape',rows),('energy',energy)]:
   for r in data:
    for key,v in r['registers'].items():w.writerow([phase,r['label'],physical_key(key,target['channel']),initial[key]['value_dec'],v])
 pending=json.loads((out/'pending-energy.json').read_text())if(out/'pending-energy.json').exists()else{}
 status=('Shape measured; energy validation pending: '+pending['reason'])if pending else(('Configuration retained'if result.get('retained')else'Initial parameters restored')if result else('Interrupted: '+failure['error']if failure else'In progress'))
 body=f'<html lang="en"><meta charset="utf-8"><title>Joint optimization</title><h1>{html.escape(out.name)}</h1><p>{html.escape(status)}</p><p><a href="report.pdf">Final PDF</a> · <a href="parameters.csv">Parameters at every step</a> · <a href="summary.json">Decision and validation</a></p>'
 body+='<p>Unavailable digital or second analog probes are not measured signals. Shape-phase pile-up is the latest sampled rate rather than a trial-integrated fraction.</p>'
 from sensitivity import session as sensitivity_session, figure as sensitivity_figure
 learning=sensitivity_session(out);(out/'sensitivity.json').write_text(json.dumps(learning,indent=2))
 fig=sensitivity_figure(learning);fig.savefig(out/'sensitivity.png',dpi=140);fig.savefig(out/'sensitivity.pdf');plt.close(fig);images.append('sensitivity.png')
 body+='<h2>Sensitivity</h2><p>'+html.escape(learning['note'])+'</p>'
 body+=''.join(f'<h2>{name}</h2><img loading="lazy" style="max-width:100%" src="{name}">'for name in images);(out/'index.html').write_text(body+'</html>')
 if pdf:
  with PdfPages(out/'report.pdf')as writer:
   fig,ax=plt.subplots(figsize=(11.69,8.27));ax.axis('off');fig.suptitle('Joint optimization · '+target_title+' · result and criteria');text=[status,'Shape: sum of tilt, tail, RMS, overshoot and undershoot, normalized to height.','Validation uses new waveforms; the lower valid score is retained without a significance threshold.','Shape limits: overshoot/undershoot below 5%, residual below 2%, total tilt below 3%.','Shape-phase pile-up is the latest sampled rate; validate it over a longer acquisition.', 'Empty or unavailable digital probes do not establish trigger timing.', 'Readout: peaking, peak averaging and baseline averaging are explored; exact settings are recorded in CSV.','Gain: fine gain remains fixed; rise/decay-dependent rescaling is recorded.','Energy: spectrum-shape tracking of the reference line; ROI width is capped.','Retain the lower valid energy score while checking shape and useful event rate.','Statistical significance is reported separately and does not block a lower valid score.', 'Input polarity and analog settings are preserved unless input clipping requires separate correction.','Probes are read after stopping; without event IDs, association to the same event cannot be established.']
   if result:text+=['Shape improvement confirmed: '+str(result.get('shape_improvement_confirmed')),'Resolution improvement confirmed: '+str(result.get('energy_improvement_confirmed'))if result.get('energy_improvement_confirmed')is not None else 'Resolution improvement not yet checked']
   import textwrap
   ax.text(0,1,'\n\n'.join(textwrap.fill(line,105)for line in text),va='top',fontsize=10);writer.savefig(fig);plt.close(fig)
   for name in images:
    fig=plt.figure(figsize=(11.69,8.27));ax=fig.add_axes([0,0,1,1]);ax.imshow(plt.imread(out/name));ax.axis('off');writer.savefig(fig);plt.close(fig)
if __name__=='__main__':main()
