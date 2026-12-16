"""Bounded adaptive x724 optimizer for a selected board and channel. User-selected peak tracked by the fixed reference spectrum.
Learns from successful and failed trials; does not substitute a continuum for a line.
"""
import argparse,json,time,datetime,math,subprocess,fcntl,os,signal
from pathlib import Path
import numpy as np
from measure import ROOT
from targeting import TargetClient as Client
from target_schema import target_info,saved_target as read_saved_target
from locked_peak import PeakWindow
from spectrum_tracker import SpectrumTracker
from adaptive_model import acquisition
from auto_roi import acquire as acquire_roi,previous_anchor,predict as predict_roi,find_roi
from selection_policy import decision as selection_decision
from sensitivity import combined as sensitivity_analysis, compatible_prior
from parameter_space import ParameterSpace
from quality_objective import balanced_quality
from acquisition_checks import stop_reason,write_settings,single_trace_config
from live_fit import publish as publish_live_fit
from resume_state import origin as resume_origin,import_history,next_trial
from shape_objective import collect as collect_shape,penalty as shape_penalty
from report import update_report
p=argparse.ArgumentParser(description=__doc__);p.add_argument('--resume-from',type=Path,help='Resume a checkpoint session after a fresh compatible reference');p.add_argument('--auto-roi',action='store_true',help='Acquire 60 seconds and fit an automatically selected ROI for the same line');p.add_argument('--auto-roi-max-width',type=int,default=800);p.add_argument('--shape',action='store_true',help='Measure real FPGA trapezoid before each energy acquisition');p.add_argument('--trials',type=int,default=6);p.add_argument('--extended',action='store_true',help='Also explore trigger/filter controls and balance resolution, pile-up and low-SNR traces');p.add_argument('--max-roi-width',type=float,help='Maximum fit ROI span in channels (default: initial ROI span)');p.add_argument('--reference-from',type=Path,help='Reuse a recent reference only with exactly unchanged register configuration');p.add_argument('--min-seconds',type=float,default=30);p.add_argument('--reference-seconds',type=float,default=1200);p.add_argument('--trial-seconds',type=float,default=600);p.add_argument('--validation-seconds',type=float,default=2400);p.add_argument('--reference-net',type=int,default=4000);p.add_argument('--trial-net',type=int,default=2000);p.add_argument('--validation-net',type=int,default=8000);p.add_argument('--peak',type=float,help='Nominal peak channel (defaults to saved target)');p.add_argument('--roi',type=float,nargs=2,metavar=('LOW','HIGH'));p.add_argument('--center-tolerance',type=float);p.add_argument('--memory-from',type=Path,help='Reuse a previous agent directory only if configuration and fresh reference agree');p.add_argument('--search-config',type=Path,help='Dashboard parameter mask and raw bounds');p.add_argument('--board',default='0');p.add_argument('--channel',type=int,default=1);args=p.parse_args();assert 0<=args.trials<=200,'Number of trials must be between 0 and 200'
assert 0<args.min_seconds<=min(args.reference_seconds,args.trial_seconds,args.validation_seconds)
assert min(args.reference_net,args.trial_net,args.validation_net)>=400
assert 20<=args.auto_roi_max_width<=4096
if args.resume_from:
 if args.reference_from or args.memory_from:raise ValueError('Resume is exclusive with legacy memory/reference options')
 args.memory_from=args.resume_from
if args.auto_roi and (args.reference_from or args.memory_from):raise ValueError('Automatic ROI requires fresh reference and fresh search data')
signal.signal(signal.SIGTERM,lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
base=Path(__file__).parent
agent_lock=os.fdopen(os.dup(int(os.environ['LUNADAQ_TUNER_LOCK_FD'])),'a+')if os.environ.get('LUNADAQ_TUNER_LOCK_FD')else open(base/'agent.lock','a+')
try:fcntl.flock(agent_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
except BlockingIOError:raise SystemExit('Another adaptive agent is already running; stop it before starting a new scan.')
agent_lock.seek(0);agent_lock.truncate();agent_lock.write(str(os.getpid()));agent_lock.flush()
saved_target=read_saved_target(base,args.board,args.channel)or {'center':700,'roi':[600,800],'tolerance':30}
center=args.peak if args.peak is not None else saved_target['center'];roi=args.roi or(saved_target['roi']if center==saved_target['center']else[center*6/7,center*8/7]);tolerance=args.center_tolerance or(saved_target['tolerance']if center==saved_target['center']else center*.045)
window=PeakWindow(center,roi,tolerance);tracker=SpectrumTracker(window,max_roi_width=args.max_roi_width or(roi[1]-roi[0]));fit=tracker.fit;accepted=tracker.accepted
out=base/('agent-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S'));out.mkdir()
(out/'target.json').write_text(json.dumps(target_info(args.board,args.channel),indent=2))
if os.environ.get('LUNADAQ_TUNER_SESSION_FILE'):Path(os.environ['LUNADAQ_TUNER_SESSION_FILE']).write_text(str(out))
c=Client(board=args.board,channel=args.channel)
if c.get('/experiment/get_run_status'):
 if os.environ.get('LUNADAQ_TUNER_SESSION_FILE'):raise RuntimeError('A run started concurrently; dashboard tuning aborted without stopping it')
 c.get('/experiment/stop_run',{})
(out/'peak-lock.json').write_text(json.dumps(window.metadata(),indent=2))
initial=c.get('/digitizer/0/registers');(out/'initial-config.json').write_text(json.dumps(initial,indent=2));oldsave=c.get('/experiment/get_save_data');oldrun=c.get('/experiment/get_run_number');newrun=oldrun;control=initial['reg_1180']['value_dec'];shift0=control&63;k0=initial['reg_115C']['value_dec'];observations=[];events=[];completed=False
# x724 legal register coordinates; categorical fields remain discrete.
expected_values={k:r['value_dec']for k,r in initial.items()};conflict_keys=[]
search_initial=resume_origin(args.resume_from)if args.resume_from else initial
space=ParameterSpace(search_initial,args.extended)
(out/'search-origin.json').write_text(json.dumps(search_initial,indent=2))
if args.shape:space.shape_reserve=180
if args.search_config:
 space.configure(json.loads(args.search_config.read_text()))
 if args.reference_from or(args.memory_from and not args.resume_from):raise ValueError('Custom search bounds require a fresh reference')
names=space.names;origin=space.origin;lo=space.lo;hi=space.hi;restore_names=space.register_names;quality_reference=None;rng=np.random.default_rng(42)
original_probe_config=initial['reg_8000']['value_dec'];working_probe_config=single_trace_config(original_probe_config)
if args.shape:
 if not args.extended:raise ValueError('Shape analysis requires extended acquisition-quality checks')
if args.shape or working_probe_config!=original_probe_config:restore_names=restore_names+['reg_8000']
(out/'probe-mode.json').write_text(json.dumps({'original':original_probe_config,'during_tuning':working_probe_config,'single_trace_during_tuning':True,'restored_on_exit':True},indent=2))
if args.extended and ((initial['reg_8000']['value_dec']>>12)&3)!=0:raise ValueError('Extended noise analysis requires trace 1 on Input')
(out/'optimizer-context.json').write_text(json.dumps({'mode':'extended-shape-v1'if args.shape else'extended-balanced-v1'if args.extended else'energy','parameter_names':names,'pileup_weight':.05,'low_snr_weight':.02,'zero_bin_weight':.05,'enabled_parameters':getattr(space,'enabled',names),'search_bounds':{name:[float(lo[i]),float(hi[i])]for i,name in enumerate(names)},'auto_roi':args.auto_roi,'shape_enabled':args.shape,'shape_weight':.02 if args.shape else 0,'shape_penalty_cap':.30 if args.shape else 0,'note':'Low-energy continuum alone is not penalized as noise; shape uses separate real FPGA probe acquisitions'},indent=2))
sensitivity_prior=None
sensitivity_bounds={name:[float(lo[i]),float(hi[i])]for i,name in enumerate(names)}
def publish_report(pdf=False):
 try:
  result=sensitivity_analysis(observations,names,sensitivity_bounds,sensitivity_prior)
  (out/'sensitivity.json').write_text(json.dumps(result,indent=2))
 except Exception as exc:print('SENSITIVITY_WARNING',str(exc),flush=True)
 try:
  result=update_report(out,make_pdf=pdf)
  print('REPORT',json.dumps(result),flush=True)
 except Exception as exc:
  (out/'report-error.json').write_text(json.dumps({'message':str(exc),'time':datetime.datetime.now().isoformat()},indent=2))
  print('REPORT_WARNING',str(exc),flush=True)
def encode(v):return space.encode(v)
def vals(v):return space.values(v)

def setvals(values,online=False):
 write_settings(c,values,expected_values,online)

def start_probe_run():
 global newrun
 newrun+=1;c.get('/experiment/set_run_number',{'value':newrun});c.get('/experiment/start_run',{});time.sleep(1)
def stop_probe_run():
 if c.get('/experiment/get_run_status'):c.get('/experiment/stop_run',{})

def measure(label,v,target=None,seconds=None,proposal=None):
 target=args.trial_net if target is None else target;seconds=args.trial_seconds if seconds is None else seconds
 global newrun
 current=c.get('/digitizer/0/registers')
 changed_externally=[k for k in restore_names if current[k]['value_dec']!=expected_values[k]]
 if changed_externally:
  conflict_keys.extend(changed_externally);raise RuntimeError('Manual parameter change detected: '+', '.join(changed_externally))
 settings=vals(v);setvals(settings);shape_quality=None
 if args.shape:
  shape_quality=collect_shape(c,setvals,start_probe_run,stop_probe_run,working_probe_config,settings,out,label)
 newrun+=1;c.get('/experiment/set_run_number',{'value':newrun});c.get('/experiment/start_run',{});time.sleep(1);h0=np.array(c.get('/histograms/0/1/energy?raw=1')['fArray']);start=time.monotonic();f=None;quality={};h=h0;rate_samples=[];wave_samples=[];last_wave=0
 while time.monotonic()-start<seconds:
  time.sleep(2);h=np.array(c.get('/histograms/0/1/energy?raw=1')['fArray']);delta=h-h0;boards=c.get('/experiment/stats');b=next(b for b in boards if b['webdaq_id']=='0');assert not b['failed'],'Hardware failure';channel=next((x for x in b['channels']if x['channel']==1),{});n=int(delta.sum());assert np.all(delta>=0),'Spectrum reset'
  rate_samples.append(dict(channel))
  if args.extended and time.monotonic()-start-last_wave>=6:
   raw=c.get('/waveforms/1/0/1');a=raw.get('fArray',[])[1:-1]
   if len(a)>100:wave_samples.append(a)
   last_wave=time.monotonic()-start
  quality={'events':n,'edge':float(delta[-9:].sum()/max(n,1)),'low':float(delta[1:17].sum()/max(n,1)),'lost_rate':channel.get('lost_rate',0),'satu_rate':channel.get('satu_rate',0),'event_rate':channel.get('event_rate',0)}
  f=fit(delta)
  live={'label':label,'run':newrun,'elapsed_s':time.monotonic()-start,'fit_center':f['centroid']if f else None,'fit_roi':f.get('roi')if f else None,'fit_warning':f.get('warning')if f else None,'tracking':tracker.last_diagnostic,'quality':quality,'target_net':target,'net':(f or{}).get('net',0),'fit_accepted':bool(accepted(f))}
  publish_live_fit(out,live,delta,f,window.roi)
  reason=stop_reason(quality,n)
  if reason:
   quality['stop_reason']=reason;break
  if accepted(f)and f['net']>=target and time.monotonic()-start>=args.min_seconds:break
 wave=c.get('/waveforms/1/0/1');c.get('/experiment/stop_run',{});w=np.array(wave.get('fArray',[])[1:-1]);clipped=bool(len(w)and(np.min(w)<=0 or np.max(w)>=16383));valid=accepted(f)and f['net']>=target and time.monotonic()-start>=args.min_seconds and quality['edge']<.01 and quality['lost_rate']==0 and quality['satu_rate']==0 and not clipped
 acquisition_quality=None;objective=float(f['resolution_pct'])if valid else None;objective_error=float(f['resolution_err_pct'])if valid else None
 if args.extended:
  if len(w)>100:wave_samples.append(w.tolist())
  acquisition_quality,score,score_error,quality_ok=balanced_quality(f,h-h0,time.monotonic()-start,rate_samples,wave_samples,quality_reference)
  valid=bool(valid and quality_ok);objective=score if valid else None;objective_error=score_error if valid else None
  np.savez_compressed(out/(label+'-noise-traces.npz'),waveforms=np.asarray(wave_samples))
 if args.shape:
  penalty,penalty_error=shape_penalty(shape_quality)
  valid=bool(valid and shape_quality['valid'])
  if valid:
   objective+=penalty;objective_error=math.hypot(objective_error,penalty_error)
  else:objective=None;objective_error=None
  acquisition_quality.update(shape_penalty=penalty,score=objective,score_error=objective_error)
 o={'label':label,'proposal':proposal,'x':encode(v),'parameters':list(map(int,v)),'registers':settings,'valid':bool(valid),'objective':objective,'error':objective_error,'acquisition_quality':acquisition_quality,'shape_quality':shape_quality,'fit':f,'quality':quality,'clipped':clipped,'run':newrun,'elapsed_s':time.monotonic()-start,'target_net':target,'target_reached':bool(f and f['net']>=target),'tracking':tracker.last_diagnostic};observations.append(o);events.append(o)
 (out/(label+'-hist.json')).write_text(json.dumps((h-h0).tolist()));(out/(label+'-wave.json')).write_text(json.dumps(wave));(out/'observations.json').write_text(json.dumps(observations,indent=2));print(json.dumps({k:o[k]for k in ['label','parameters','valid','objective','error','quality','acquisition_quality','shape_quality','tracking','elapsed_s','target_reached']}),flush=True)
 publish_report()
 return o

def candidate(best):
 pool=[]
 center=np.array(best['parameters'],dtype=float)
 # Coordinate proposals give interpretable first steps; combinations allow
 # the GP to investigate interactions once evidence has accumulated.
 for q in space.coordinates(center):pool.append(q)
 # Learn local admissible moves before proposing interacting changes.
 if sum(o.get('valid',False)for o in observations)>=3:
  pool.extend(np.clip(center+rng.normal(0,.12,size=(150,len(names)))*(hi-lo),lo,hi))
 if sum(o.get('valid',False)for o in observations)>=6:
  pool.extend(lo+rng.random((250,len(names)))*(hi-lo))
 pool=np.unique(np.rint(np.clip(np.array(pool),lo,hi)).astype(int),axis=0);valid=[]
 for v in pool:
  if not space.legal(v):continue
  if any(np.linalg.norm(np.array(encode(v))-np.array(o['x']))<.03 for o in observations):continue
  valid.append(v)
 if not valid:return None,{'reason':'All legal candidates in the selected parameter space were measured'}
 pool=np.array(valid);xx=np.array([encode(v)for v in pool]);score,sd,feas=acquisition(xx,observations)
 learning=sensitivity_analysis(observations,names,sensitivity_bounds,sensitivity_prior)
 weights=np.array([r['priority']for r in learning['parameters']]);moves=np.abs(xx-np.array(encode(center)))
 priority=np.sum(moves*weights,axis=1)/np.maximum(moves.sum(axis=1),1e-12)
 i=int(np.argmax(score*priority));return pool[i],{'expected_improvement':float(score[i]),'model_uncertainty':float(sd[i]),'feasibility_probability':float(feas[i]),'sensitivity_priority':float(priority[i]),'sensitivity_prior':learning.get('prior_source')}
def diagnostic_candidate(best):
 center=np.array(best['parameters'],dtype=float)
 learning=sensitivity_analysis(observations,names,sensitivity_bounds,sensitivity_prior)
 choices=[]
 for q in space.coordinates(center):
  q=np.rint(np.clip(q,lo,hi)).astype(int)
  changed=np.flatnonzero(q!=center)
  if len(changed)!=1 or not space.legal(q):continue
  j=int(changed[0]);r=learning['parameters'][j]
  # Repeated matched measurements distinguish a small effect from a noisy test.
  priority=(1 if r['status']=='uncertain' else .5)*r['priority']/(1+r['pairs'])
  choices.append((priority+rng.uniform(0,.01),q,j))
 if not choices:return candidate(best)
 _,q,j=max(choices,key=lambda item:item[0])
 return q,{'reason':'One-coordinate sensitivity probe after a repeated anchor','sensitivity_parameter':names[j]}
try:
 c.get('/experiment/set_save_data',{'value':False})
 if working_probe_config!=original_probe_config:setvals({'reg_8000':working_probe_config})
 if args.auto_roi:
  setvals(vals(origin));preview=acquire_roi(c,start_probe_run,stop_probe_run,out,seconds=60)
  anchor=previous_anchor(base,out,args.board,args.channel,hint=center);predicted,alignment=predict_roi(preview,center,anchor)
  selection=find_roi(preview,predicted,args.auto_roi_max_width);selection.update(alignment=alignment,original_hint=center,preview_seconds=60)
  (out/'auto-roi.json').write_text(json.dumps(selection,indent=2))
  center=selection['center'];roi=selection['roi'];window=PeakWindow(center,roi,min(150,(roi[1]-roi[0])/3));tracker=SpectrumTracker(window,max_roi_width=roi[1]-roi[0]);fit=tracker.fit;accepted=tracker.accepted
  (out/'peak-lock.json').write_text(json.dumps(window.metadata(),indent=2));print('AUTO_ROI',json.dumps(selection),flush=True)
 if args.reference_from:
  old_initial=json.loads((args.reference_from/'initial-config.json').read_text());old_rows=json.loads((args.reference_from/'observations.json').read_text());reference=next(o for o in old_rows if o['label']=='reference');ref_file=args.reference_from/'reference-hist.json'
  assert all(initial[k]['value_dec']==old_initial[k]['value_dec']for k in initial),'Register configuration changed; acquire a new reference'
  assert time.time()-ref_file.stat().st_mtime<900,'Reference too old to reuse automatically'
  assert not args.extended or(reference.get('acquisition_quality')and len(reference['parameters'])==len(names)),'Extended mode requires reference waveform-quality measurements'
  assert window.accepted(reference['fit'])and reference['fit']['net']>=args.reference_net and reference['elapsed_s']>=args.min_seconds,'Reference statistics or ROI mismatch'
  import shutil
  shutil.copy2(ref_file,out/'reference-hist.json');reference=dict(reference);reference['label']='reference';reference['x']=encode(reference['parameters']);observations.append(reference)
  (out/'observations.json').write_text(json.dumps(observations,indent=2));print('REFERENCE_REUSED',str(args.reference_from),flush=True)
 else:
  reference=measure('reference',origin,target=args.reference_net,seconds=args.reference_seconds)
 if not(reference['valid']and reference['target_reached']):
  rf=reference.get('fit')or{};reasons=[]
  if not reference.get('target_reached'):
   net=rf.get('net',0);elapsed=reference.get('elapsed_s',0);rate=net/max(elapsed,1)
   reasons.append(f"Insufficient peak statistics: {net:.0f}/{args.reference_net} net counts in {elapsed:.0f} s")
   if accepted(rf)and rate>0:reasons.append(f"At the measured peak rate ({rate:.2f}/s), allow at least {math.ceil(1.5*args.reference_net/rate)} s using --reference-seconds")
  if not accepted(rf):reasons.append('Peak fit/tracking rejected: '+str(rf.get('warning')or tracker.last_diagnostic or 'check peak center and ROI'))
  if reference.get('clipped'):reasons.append('Clipped waveform')
  if args.shape and not(reference.get('shape_quality')or{}).get('valid'):reasons.append((reference.get('shape_quality')or{}).get('reason','Invalid FPGA trapezoid probe'))
  if reference.get('quality',{}).get('stop_reason'):reasons.append(reference['quality']['stop_reason'])
  reasons.append('Quality diagnostics: '+json.dumps({'quality':reference.get('quality'),'acquisition_quality':reference.get('acquisition_quality')}))
  raise RuntimeError('; '.join(reasons))
 tracker.set_reference(json.loads((out/'reference-hist.json').read_text()),reference['fit']);best=reference
 quality_reference=reference.get('acquisition_quality')if args.extended else None
 (out/'tracking-reference.json').write_text(json.dumps(tracker.metadata(),indent=2))
 if args.memory_from:
  old_initial=resume_origin(args.memory_from);old_observations=json.loads((args.memory_from/'observations.json').read_text());old_reference=next(o for o in old_observations if o['label']=='reference')
  fixed=['reg_116C','reg_1198','reg_1154','reg_1158','reg_1138','reg_8020','reg_8000']
  same=all(search_initial[k]['value_dec']==old_initial[k]['value_dec'] for k in fixed)
  old_window=json.loads((args.memory_from/'peak-lock.json').read_text())if(args.memory_from/'peak-lock.json').exists()else {'roi':[600,800]}
  same=bool(same and old_window.get('roi')==window.roi and (old_initial['reg_1180']['value_dec']&63)==(search_initial['reg_1180']['value_dec']&63))
  old_tracking=json.loads((args.memory_from/'tracking-reference.json').read_text())if(args.memory_from/'tracking-reference.json').exists()else {}
  same=bool(same and old_tracking.get('tracking_version')==1)
  old_context=json.loads((args.memory_from/'optimizer-context.json').read_text())if(args.memory_from/'optimizer-context.json').exists()else {'mode':'energy','parameter_names':['reg_115C','reg_1160','reg_1168','reg_1164']}
  same=bool(same and old_context['mode']==('extended-shape-v1'if args.shape else'extended-balanced-v1'if args.extended else'energy')and old_context['parameter_names']==names)
  gain_ok=abs(reference['fit']['centroid']/old_reference['fit']['centroid']-1)<.02
  if args.resume_from:
   from resume_state import gain_compatible
   gain_ok,registration=gain_compatible(old_reference,reference,json.loads((args.memory_from/'reference-hist.json').read_text()),json.loads((out/'reference-hist.json').read_text()))
   (out/'resume-registration.json').write_text(json.dumps({'accepted':gain_ok,'registration':registration},indent=2))
  same=bool(same and gain_ok and abs(reference['objective']-old_reference['objective'])<3*math.hypot(reference['error'],old_reference['error']))
  if args.resume_from:
   same=bool(same and old_context.get('search_bounds')==sensitivity_bounds)
   if not same:raise RuntimeError('Fresh reference or search context differs from checkpoint; historical data retained but no resumed exploration started')
  imported=0
  if same:
   for entry in import_history(args.memory_from,out,old_observations,space):observations.append(entry);imported+=1
   best=min([o for o in observations if o.get('valid')],key=lambda o:o['objective'])
   (out/'observations.json').write_text(json.dumps(observations,indent=2))
  print('MEMORY',json.dumps({'path':str(args.memory_from),'accepted':same,'observations_imported':imported}),flush=True)
 sensitivity_prior=compatible_prior(base,out,initial,names,sensitivity_bounds,reference,{'board':args.board,'channel':args.channel},'extended-shape-v1'if args.shape else'extended-balanced-v1'if args.extended else'energy')
 if sensitivity_prior:print('SENSITIVITY_MEMORY',sensitivity_prior['source'],flush=True)
 trial_offset=next_trial(old_observations)if args.resume_from else 0
 if args.resume_from:
  state=json.loads((args.resume_from/'optimizer-rng.json').read_text())if(args.resume_from/'optimizer-rng.json').exists()else None
  if state:rng.bit_generator.state=state
  (out/'resume-info.json').write_text(json.dumps({'source':str(args.resume_from),'historical_observations':imported,'next_trial':trial_offset+1,'rng_restored':bool(state),'fresh_reference':True},indent=2))
 for i in range(trial_offset,trial_offset+args.trials):
  if args.resume_from and i==trial_offset:
   v=ParameterSpace(initial,args.extended).origin;reason={'reason':'Repeat the interrupted checkpoint configuration'}
  elif i%4==0:
   v=np.array(best['parameters']);reason={'reason':'Repeated anchor for sensitivity and drift checks'}
  elif i%4==1:v,reason=diagnostic_candidate(best)
  else:v,reason=candidate(best)
  if v is None:
   print('SEARCH_EXHAUSTED',json.dumps(reason),flush=True);break
  (out/'optimizer-rng.json').write_text(json.dumps(rng.bit_generator.state,indent=2))
  print('PROPOSAL',json.dumps({'trial':i+1,'parameters':v.tolist(),**reason}),flush=True);o=measure('trial_'+str(i+1),v,proposal=reason)
  if o['valid']and o['objective']<best['objective']:best=o
 if best is not reference:
  validation=measure('validation',best['parameters'],target=args.validation_net,seconds=args.validation_seconds)
 else:validation=None
 retained,improved=selection_decision(reference,validation)
 selected=validation if retained else reference
 current=c.get('/digitizer/0/registers');changed_externally=[k for k in restore_names if current[k]['value_dec']!=expected_values[k]]
 if changed_externally:
  conflict_keys.extend(changed_externally);raise RuntimeError('Manual parameter change detected before final apply: '+', '.join(changed_externally))
 chosen={k:initial[k]['value_dec']for k in restore_names};chosen.update(selected['registers']);setvals(chosen,True);completed=True
 summary={'reference':reference,'selected':selected,'retained':retained,'selection_policy':'best-valid-score','selection_reason':'Lower valid validation score retained regardless of significance' if retained else 'Reference has the lower valid score or candidate validation is invalid','validation':validation,'improvement_confirmed':bool(improved),'applied':chosen,'run_active':False,'optimizer':'noise-aware Matérn Gaussian-process expected improvement with feasibility learning','mode':'extended-shape-v1'if args.shape else'extended-balanced-v1'if args.extended else'energy','parameter_names':names,'peak_lock':window.metadata(),'tracking':tracker.metadata(),'acquisition_policy':{'min_seconds':args.min_seconds,'reference_max_s':args.reference_seconds,'trial_max_s':args.trial_seconds,'validation_max_s':args.validation_seconds,'reference_net':args.reference_net,'trial_net':args.trial_net,'validation_net':args.validation_net}};(out/'summary.json').write_text(json.dumps(summary,indent=2));print('SUMMARY',json.dumps({'path':str(out),'improvement_confirmed':bool(improved),'reference_resolution':reference['fit']['resolution_pct'],'selected_resolution':summary['selected']['fit']['resolution_pct'],'reference_score':reference['objective'],'selected_score':summary['selected']['objective']}),flush=True)
except BaseException as exc:
 (out/'failure.json').write_text(json.dumps({'type':type(exc).__name__,'message':str(exc),'conflict_keys':conflict_keys,'time':datetime.datetime.now().isoformat()},indent=2))
 raise
finally:
 try:
  if c.get('/experiment/get_run_status'):c.get('/experiment/stop_run',{})
  try:
   if not completed:
    current=c.get('/digitizer/0/registers')
    restore={k:initial[k]['value_dec']for k in restore_names if current[k]['value_dec']==expected_values[k]}
    setvals(restore,True)
   elif working_probe_config!=original_probe_config:
    current=c.get('/digitizer/0/registers')
    if current['reg_8000']['value_dec']==expected_values['reg_8000']:setvals({'reg_8000':original_probe_config})
  finally:
   try:c.get('/experiment/set_save_data',{'value':oldsave})
   finally:c.get('/experiment/set_run_number',{'value':newrun+1})
 finally:
  publish_report(pdf=True)
