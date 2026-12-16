"""Dedicated CH1 decay scan on real FPGA trapezoid probes; restores on failure."""
import argparse,datetime,fcntl,json,math,time,html,signal
from pathlib import Path
import numpy as np
from scipy.optimize import least_squares
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.backends.backend_pdf import PdfPages
from measure import Client

def shape(w,k,flat):
 y=np.asarray(w,float);n=len(y);x=np.arange(n);b=np.median(y[:80]);sgn=1 if y.max()-b>=b-y.min()else -1;z=sgn*(y-b);amp=np.max(z)
 sigma=max(.5,1.4826*np.median(np.abs(y[:80]-b)))
 if n<200 or amp<max(30,20*sigma):return None
 if np.max(np.abs(np.diff(y)))>8000:return None
 cross=np.flatnonzero(z>.2*amp)
 if not len(cross):return None
 t0=float(cross[0]-.2*k)
 def template(t):return np.clip((x-t)/k,0,1)-np.clip((x-t-k-flat)/k,0,1)
 stop=min(n,int(t0+2*k+flat+200));xx=slice(0,stop)
 fit=least_squares(lambda v:(v[0]*template(v[1])+v[2]-z)[xx]/amp,[amp,t0,0],bounds=([amp*.3,max(50,t0-k),-amp*.2],[amp*2,min(n-2*k-flat-10,t0+k),amp*.2]),loss='soft_l1',f_scale=.02,max_nfev=45)
 a,t,c=fit.x;top0=int(math.ceil(t+k+.15*flat));top1=int(t+k+.85*flat);tail0=int(math.ceil(t+2*k+flat+max(5,.1*k)));tail1=min(n,tail0+150)
 if top1-top0<20 or tail1-tail0<30:return None
 norm=(z-c)/a;slope=np.polyfit(x[top0:top1],norm[top0:top1],1)[0];tilt=100*slope*flat;tail=100*np.median(norm[tail0:tail1]);rmse=100*np.sqrt(np.mean((norm[int(t):tail1]-template(t)[int(t):tail1])**2))
 if rmse>15:return None
 excursion=(z/a)[int(t):tail1];overshoot=100*max(0,float(np.max(excursion))-1);undershoot=100*max(0,-float(np.min(excursion)));score=abs(tilt)+abs(tail)+rmse+overshoot+undershoot
 return dict(start=float(t),height=float(a),tilt_pct=float(tilt),tail_pct=float(tail),model_rmse_pct=float(rmse),score=float(score),overshoot_pct=float(overshoot),undershoot_pct=float(undershoot),baseline=float(b),sign=sgn,top=[top0,top1],tail=[tail0,tail1])

def summary(metrics):
 keys=['tilt_pct','tail_pct','model_rmse_pct','overshoot_pct','undershoot_pct','score'];out={k:float(np.median([m[k]for m in metrics]))for k in keys};out['score_se']=float(1.4826*np.median(np.abs(np.array([m['score']for m in metrics])-out['score']))/np.sqrt(len(metrics)));return out

def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--count',type=int,default=35);p.add_argument('--seconds',type=int,default=25);p.add_argument('--no-fine',action='store_true');p.add_argument('--taus',type=int,nargs='+',default=[10,15,20,25,40,50,65,85,110,150,220,330]);a=p.parse_args()
 signal.signal(signal.SIGTERM,lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
 base=Path(__file__).parent;lock=(base/'agent.lock').open('a+')
 try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
 except BlockingIOError:raise SystemExit('Optimizer active: cannot change its settings concurrently')
 c=Client()
 if c.get('/experiment/get_run_status'):raise SystemExit('Run active: stop it before this dedicated scan')
 initial=c.get('/digitizer/0/registers');values={k:v['value_dec']for k,v in initial.items()};tau0=values['reg_1168'];cfg=values['reg_8000'];k=values['reg_115C'];flat=values['reg_1160'];pre=2*values['reg_1138'];record=2*values['reg_8020']
 if pre+2*k+flat+180>record:raise SystemExit('Record too short to judge trapezoid tail; no settings changed')
 out=base/('pole-zero-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S'));out.mkdir();(out/'initial-config.json').write_text(json.dumps(initial,indent=2));oldsave=c.get('/experiment/get_save_data');run=c.get('/experiment/get_run_number');rows=[];selected=tau0;complete=False
 print('SESSION',out,flush=True)
 def put(key,value,online=False):
  r=c.get('/digitizer/0/setting/'+key,{'value':int(value),'online':online});assert r['saved']and(not online or r['written']),r
 def stop():
  if c.get('/experiment/get_run_status'):c.get('/experiment/stop_run',{})
 def collect(probe,count,seconds):
  nonlocal run
  stop();put('reg_8000',(cfg&~(3<<12))|(probe<<12));run+=1;c.get('/experiment/set_run_number',{'value':run});c.get('/experiment/start_run',{});time.sleep(1)
  waves=[];seen=set();start=time.monotonic()
  while len(waves)<count and time.monotonic()-start<seconds:
   raw=c.get('/waveforms/1/0/1?kind=good');w=raw.get('fArray',[])[1:-1];key=hash(tuple(w))
   if len(w)>100 and key not in seen:seen.add(key);waves.append(w)
   time.sleep(.15)
  stats=c.get('/experiment/stats');stop();b=next(b for b in stats if b['webdaq_id']=='0');assert not b['failed'],'Hardware connection failed'
  return waves,next((q for q in b['channels']if q['channel']==1),{})
 def measure(tau,label):
  put('reg_1168',tau);ww,rates=collect(3,a.count,a.seconds);np.savez_compressed(out/(label+'.npz'),samples=np.asarray(ww),sample_period_ns=10)
  valid=[];indices=[]
  for i,w in enumerate(ww):
   try:m=shape(w,k,flat)
   except (ValueError,RuntimeError):m=None
   if m is not None:valid.append(m);indices.append(i)
  eligible=sum(np.max(np.abs(np.asarray(w,float)-np.median(w[:80])))>=max(30,20*max(.5,1.4826*np.median(np.abs(np.asarray(w[:80],float)-np.median(w[:80])))))for w in ww)
  row=dict(eligible=int(eligible),label=label,tau_samples=int(tau),tau_ns=int(tau)*10,traces=len(ww),usable=len(valid),metrics=valid,indices=indices,rates=rates)
  if valid:row.update(summary(valid))
  row['valid']=bool(len(valid)>=12 and len(valid)>=.75*max(eligible,1) and rates.get('lost_rate',0)==0 and rates.get('satu_rate',0)==0)
  rows.append(row);(out/'observations.json').write_text(json.dumps(rows,indent=2));print(json.dumps({q:v for q,v in row.items()if q not in ['metrics','indices']}),flush=True);return row
 try:
  c.get('/experiment/set_save_data',{'value':False})
  input_waves,_=collect(0,25,20);np.savez_compressed(out/'input.npz',samples=np.asarray(input_waves),sample_period_ns=10)
  if len(input_waves)<5 or any(min(w)<=0 or max(w)>=16383 for w in input_waves):raise RuntimeError('Insufficient input waveforms or input clipping')
  reference=measure(tau0,'reference')
  for tau in sorted(set(a.taus)-set([tau0])):measure(tau,f'tau-{tau}')
  good=[r for r in rows if r['valid']]
  if good:
   best=min(good,key=lambda r:r['score']);b=best['tau_samples']
   for tau in ([]if a.no_fine else sorted(set([max(5,b-1),b+1])-set(r['tau_samples']for r in rows))):measure(tau,f'fine-{tau}')
   best=min([r for r in rows if r['valid']],key=lambda r:r['score'])
   validation=measure(best['tau_samples'],'validation')
   improved=bool(reference['valid']and validation['valid']and validation['score']+2*math.hypot(reference['score_se'],validation['score_se'])<reference['score']and abs(validation['tilt_pct'])<3 and abs(validation['tail_pct'])<2 and validation['model_rmse_pct']<8 and validation['overshoot_pct']<5 and validation['undershoot_pct']<5)
   if improved:selected=best['tau_samples']
  else:validation=None;improved=False
  complete=True
  result=dict(complete=True,initial_tau_ns=tau0*10,selected_tau_ns=selected*10,improvement_confirmed=improved,validation=validation,criterion='Median |full-flat-top tilt| + |tail residual| + ideal-template RMS + overshoot + undershoot, normalized to height; independent validation and 2 combined robust SE; tilt<3%, tail<2%, RMS<8%, overshoot<5%, undershoot<5%. Shape only, no resolution claim.',run_active=False)
  (out/'summary.json').write_text(json.dumps(result,indent=2));print('RESULT',json.dumps({q:v for q,v in result.items()if q!='validation'}),flush=True)
 except BaseException as e:
  (out/'failure.json').write_text(json.dumps({'error':str(e)},indent=2));raise
 finally:
  stop();put('reg_1168',selected if complete else tau0,True);put('reg_8000',cfg);c.get('/experiment/set_save_data',{'value':oldsave});c.get('/experiment/set_run_number',{'value':run+1})
  (out/'final-config.json').write_text(json.dumps(c.get('/digitizer/0/registers'),indent=2))
  render(out,rows,k,flat,selected)
  print('REPORT',out/'report.pdf',flush=True)

def render(out,rows,k,flat,selected):
 images=[]
 with PdfPages(out/'report.pdf')as pdf:
  result=json.loads((out/'summary.json').read_text())if(out/'summary.json').exists()else{}
  fig,ax=plt.subplots(figsize=(11.69,8.27));ax.axis('off');fig.suptitle('Pole-zero scan · result and method')
  import textwrap
  notes=[f"Initial decay: {result.get('initial_tau_ns','n/a')} ns; final: {selected*10} ns.",
   'Improvement confirmed with independent measurements: '+str(result.get('improvement_confirmed','partial measurement')),
   'Final decision: '+result.get('reason','Full shape criteria applied, including overshoot and undershoot.'),
   'Only decay time changes. Rise, flat top, peaking, threshold and fine gain remain fixed; probe selection is temporary.',
   'Overshoot and undershoot are checked in addition to flat-top tilt.',
   'The trapezoid probe is produced by the FPGA. The dashed ideal model is a geometric reference, not a reconstruction.',
   'Metrics: tilt over the central 70% of the flat top, tail residual over 150 samples, and ideal-template RMS, normalized to pulse height.',
   'Per-waveform score: absolute flat-top tilt plus absolute tail residual, RMS, overshoot and undershoot in percent. Compare median scores.',
   'Requires at least 12 usable waveforms and 75% of eligible pulses, with amplitude at least max(30 codes, 20 baseline sigmas). Small pulses are not automatically classified as noise.',
   'This shape-only scan retains a change after an independent improvement exceeding two combined robust standard errors, with tilt below 3%, residual below 2%, RMS below 8% and overshoot/undershoot below 5%; otherwise it restores the initial value.',
   'Shape-only scan: does not establish improved energy resolution. Waveforms are separate events; alignment is estimated by fitting rather than a measured digital trigger.',
   'Decay time is digital compensation and does not change the physical input pulse. One constant may not correct every pulse component.'
  ]
  ax.text(0,1,'\n\n'.join(textwrap.fill(t,110)for t in notes),va='top',fontsize=9,linespacing=1.2)
  fig.savefig(out/'method.png',dpi=140);pdf.savefig(fig);plt.close(fig);images.append('method.png')
  if(out/'input.npz').exists():
   inputs=np.load(out/'input.npz')['samples'];fig,axs=plt.subplots(2,1,figsize=(11.69,8.27));fig.subplots_adjust(bottom=.15,hspace=.35);fig.suptitle('Recorded FPGA input: pulse and tail before energy shaping')
   for w in inputs[:15]:
    xx=np.arange(len(w))*.01;axs[0].plot(xx,w,lw=.6,alpha=.5);axs[1].plot(xx,w,lw=.6,alpha=.5)
   axs[0].set(xlabel='Time in record [µs]',ylabel='Input probe codes');axs[1].set(xlabel='Time in record [µs]',ylabel='Input probe codes',xlim=(1.5,4))
   fig.text(.05,.04,'Recorded input waveforms from distinct events with different amplitudes. Probe direction may reflect digital inversion.\nDecay time modifies digital compensation, not these physical input pulses.',fontsize=9)
   fig.savefig(out/'input.png',dpi=140);pdf.savefig(fig);plt.close(fig);images.append('input.png')
  fig,axs=plt.subplots(2,2,figsize=(11.69,8.27),layout='constrained');fig.suptitle(f'Pole-zero CH1 · rise {k*10} ns · flat {flat*10} ns · selected decay {selected*10} ns')
  for ax,key,title in zip(axs.flat,['score','tilt_pct','tail_pct','model_rmse_pct'],['Overall shape error','Full flat-top slope [%]','Post-trapezoid residual [%]','RMS relative to ideal trapezoid [%]']):
   for r in rows:
    if key in r:ax.plot(r['tau_ns'],r[key],'o',color='tab:blue'if r['valid']else'tab:red')
   ax.set(xlabel='Decay Time [ns]',ylabel=title);ax.axvline(selected*10,color='green',ls='--');ax.grid(alpha=.2)
  fig.savefig(out/'summary.png',dpi=140);pdf.savefig(fig);plt.close(fig);images.append('summary.png')
  compare=[next((r for r in rows if r['label']==label),None)for label in ['reference','validation']]
  if all(r and r['metrics']for r in compare):
   fig,axs=plt.subplots(2,1,figsize=(11.69,8.27));fig.subplots_adjust(bottom=.2,hspace=.35);fig.suptitle('Final comparison · reference and validated candidate')
   xx=np.arange(-80,2*k+flat+200)
   for r,color in zip(compare,['tab:blue','tab:orange']):
    ww=np.load(out/(r['label']+'.npz'))['samples'];aligned=[]
    for i,m in zip(r['indices'],r['metrics']):
     yy=m['sign']*(ww[i]-m['baseline'])/m['height'];aligned.append(np.interp(xx+m['start'],np.arange(len(yy)),yy))
    med=np.median(aligned,axis=0);low,high=np.percentile(aligned,[10,90],axis=0)
    for ax in axs:
     ax.plot(xx*.01,med,color=color,label=f"Decay {r['tau_ns']} ns, n={len(aligned)}");ax.fill_between(xx*.01,low,high,color=color,alpha=.12)
   ideal=np.clip(xx/k,0,1)-np.clip((xx-k-flat)/k,0,1)
   for ax in axs:ax.plot(xx*.01,ideal,'k--',lw=.8,label='Ideal trapezoid');ax.legend(fontsize=8);ax.set(xlabel='Time from estimated leading edge [µs]',ylabel='Normalized amplitude')
   axs[1].set(xlim=(k*.01,(k+flat)*.01),ylim=(.85,1.12));axs[1].set_title('Flat-top detail and initial distortion')
   fig.text(.05,.04,'Median and 10–90% waveform intervals show pulse variability, not uncertainty of the mean.\nDistinct events are fit-aligned for shape comparison, not trigger-delay measurement.\nThe retained configuration is identified on the first page.',fontsize=9)
   fig.savefig(out/'comparison.png',dpi=150);pdf.savefig(fig);plt.close(fig);images.append('comparison.png')
  for row in rows:
   ww=np.load(out/(row['label']+'.npz'))['samples'];fig,axs=plt.subplots(2,1,figsize=(11.69,8.27));fig.subplots_adjust(bottom=.22,hspace=.35);fig.suptitle(f"{row['label']} · Decay {row['tau_ns']} ns · {row['usable']}/{row['traces']} usable traces")
   if row['metrics']:
    index=int(np.argmin([abs(m['score']-row['score'])for m in row['metrics']]));m=row['metrics'][index];w=ww[row['indices'][index]];t=np.arange(len(w))*.01;axs[0].plot(t,w,lw=.8);axs[0].axvspan(m['top'][0]*.01,m['top'][1]*.01,color='gold',alpha=.3,label='Flat-top evaluation window');axs[0].axvspan(m['tail'][0]*.01,m['tail'][1]*.01,color='green',alpha=.2,label='Tail residual');axs[0].legend(fontsize=8);axs[0].set(xlabel='Time in record [µs]',ylabel='FPGA probe codes')
    xx=np.arange(-100,2*k+flat+250)
    for i,mm in zip(row['indices'][:25],row['metrics'][:25]):
     normalized=(mm['sign']*(ww[i]-mm['baseline']))/mm['height'];axs[1].plot(xx*.01,np.interp(xx+mm['start'],np.arange(len(ww[i])),normalized),alpha=.2,lw=.6,color='tab:blue')
    ideal=np.clip(xx/k,0,1)-np.clip((xx-k-flat)/k,0,1);axs[1].plot(xx*.01,ideal,'k--',label='Ideal trapezoid: configured timings');axs[1].legend();axs[1].set(xlabel='Time from fit-estimated leading edge [µs]',ylabel='Normalized amplitude')
   elif len(ww):
    for w in ww[:8]:axs[0].plot(np.arange(len(w))*.01,w,lw=.6,alpha=.5)
    axs[0].set(xlabel='Time in record [µs]',ylabel='FPGA probe codes');axs[1].text(.05,.5,'No waveform meets the shape criteria; point excluded.',transform=axs[1].transAxes)
   fig.text(.05,.03,'Measured FPGA trapezoid on its own scale; alignment is estimated by fitting.\nSeparate events are overlaid for shape comparison, not simultaneity. Fine gain is fixed.\nDecay compensation does not modify the analog signal. Shape quality alone does not establish improved energy resolution.',fontsize=9)
   name=row['label']+'.png';fig.savefig(out/name,dpi=130);pdf.savefig(fig);plt.close(fig);images.append(name)
 text='<html lang="en"><meta charset="utf-8"><title>Scan pole-zero</title><h1>Scan Decay Time CH1</h1><p><a href="report.pdf">PDF</a> · <a href="observations.json">Metrics and parameters</a> · <a href="summary.json">Final decision</a></p>'
 text+=''.join(f'<h2>{html.escape(s)}</h2><img style="max-width:100%" src="{s}">'for s in images)
 (out/'index.html').write_text(text+'</html>')
if __name__=='__main__':main()
