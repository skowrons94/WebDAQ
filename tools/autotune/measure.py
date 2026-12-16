"""Measure CH1 waveforms; no hardware writes. Polling samples latest traces, not every event."""
import argparse,json,time,hashlib,datetime,os
from pathlib import Path
import urllib.request
import numpy as np
from scipy.optimize import least_squares
from scipy.ndimage import uniform_filter1d
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
ROOT=Path(os.environ.get('LUNADAQ_PROFILE_DIR',str(Path.cwd())))
BASE=os.environ.get('LUNADAQ_API_URL','http://127.0.0.1:5001')
class Client:
 def __init__(self):
  self.token=os.environ.get('LUNADAQ_API_TOKEN')
  if self.token:return
  c=json.loads((ROOT/'local_credentials.json').read_text());self.token=None
  l=self.get('/login',{k:c[k] for k in ['username','password']});self.token=l.get('token') or l.get('access_token')
 def get(self,path,data=None):
  h={'Content-Type':'application/json'}
  if self.token:h['Authorization']='Bearer '+self.token
  with urllib.request.urlopen(urllib.request.Request(BASE+path,data=json.dumps(data).encode() if data is not None else None,headers=h),timeout=10) as r:return json.load(r)
def features(w):
 baseline=float(np.median(w[:100]));sigma=float(1.4826*np.median(np.abs(w[:100]-baseline)));sigma=max(sigma,.5)
 sign=1 if w.max()-baseline>=baseline-w.min() else -1
 y=sign*(w-baseline);smooth=uniform_filter1d(y,size=3);peak=int(np.argmax(smooth));amp=float(smooth[peak])
 out=dict(baseline=baseline,noise_sigma=sigma,trace_sign=sign,peak_sample=peak,amplitude=amp,accepted=False)
 if peak<110 or peak>len(w)-100 or amp<max(30,15*sigma) or w.min()<5 or w.max()>16378:return out
 # Reject a disturbed pretrigger and fits whose pulse tail never settles.
 if np.ptp(w[:100])>max(12*sigma,25):return out
 before=smooth[100:peak+1]
 t10=np.flatnonzero(before>=.1*amp);t90=np.flatnonzero(before>=.9*amp)
 if not len(t10) or not len(t90):return out
 rise=max(1,int(t90[0]-t10[0]));start=peak+max(2,rise//3)
 stops=np.flatnonzero(smooth[start:]<max(.08*amp,5*sigma));stop=start+int(stops[0]) if len(stops) else min(len(w)-50,peak+1000)
 if stop-start<10:return out
 xx=np.arange(stop-start,dtype=float);yy=y[start:stop]
 guess=max(2,(stop-start)/2.3)
 fit=least_squares(lambda v:(v[0]*np.exp(-xx/v[1])+v[2]-yy)/sigma,[float(yy[0]),guess,0.],bounds=([0,1,-5*sigma],[3*amp,10000,5*sigma]),loss='soft_l1')
 pred=fit.x[0]*np.exp(-xx/fit.x[1])+fit.x[2];r2=float(1-np.sum((yy-pred)**2)/max(np.sum((yy-yy.mean())**2),1))
 out.update(rise_10_90_ns=rise*10,tau_ns=float(fit.x[1]*10),tail_r2=r2,tail_start=start,tail_stop=stop,accepted=bool(r2>.97 and fit.x[1]<5000))
 return out

def main():
 p=argparse.ArgumentParser();p.add_argument('--count',type=int,default=200);p.add_argument('--seconds',type=int,default=45);p.add_argument('--resume',type=Path);args=p.parse_args()
 out=args.resume or Path(__file__).parent/datetime.datetime.now().strftime('%Y%m%d-%H%M%S');out.mkdir(exist_ok=True)
 c=Client();assert c.get('/experiment/get_run_status') is True,'Run must be active'
 config=c.get('/digitizer/0/registers');(out/'config-before.json').write_text(json.dumps(config,indent=2));start_stats=c.get('/experiment/stats');hist_before=c.get('/histograms/0/1');waves=[];seen=set();start=time.monotonic()
 if args.resume:waves=list(np.load(out/'waveforms.npz')['waveforms'])
 while not args.resume and len(waves)<args.count and time.monotonic()-start<args.seconds:
  d=c.get('/waveforms/1/0/1?kind=good');w=np.asarray(d.get('fArray',[])[1:-1],dtype=np.float64)
  if len(w)==2000:
   digest=hashlib.sha256(w.tobytes()).digest()
   if digest not in seen:seen.add(digest);waves.append(w)
  time.sleep(.1)
 if len(waves)<20:raise RuntimeError(f'Only {len(waves)} distinct good-event traces; insufficient data')
 waves=np.asarray(waves);np.savez_compressed(out/'waveforms.npz',waveforms=waves,sample_period_ns=10)
 measured=[features(w) for w in waves];good=[f for f in measured if f['accepted']];(out/'features.json').write_text(json.dumps(measured,indent=2))
 def quant(key,rows=good):return {str(q):float(np.percentile([f[key] for f in rows],q)) for q in [10,50,90]} if rows else None
 report=dict(traces=len(waves),accepted_tail_fits=len(good),baseline=quant('baseline',measured),noise_sigma_adc=quant('noise_sigma',measured),amplitude_adc=quant('amplitude',measured),rise_ns=quant('rise_10_90_ns'),tau_ns=quant('tau_ns'),trace_positive_fraction=float(np.mean([f['trace_sign']>0 for f in measured])),stats_before=start_stats,stats_after=c.get('/experiment/stats'),sample_period_ns=10,limitations=['Latest good-event traces sampled by polling; not an unbiased event stream','No energy calibration or resolution optimum inferred from pulse amplitudes','ADC noise does not directly set RC-CR2 trigger threshold'])
 (out/'report.json').write_text(json.dumps(report,indent=2));(out/'hist-before.json').write_text(json.dumps(hist_before));(out/'hist-after.json').write_text(json.dumps(c.get('/histograms/0/1')))
 fig,ax=plt.subplots(2,2,figsize=(11,7),layout='constrained')
 for w,f in list(zip(waves,measured))[:35]:
  sign=f['trace_sign'];ax[0,0].plot(np.arange(len(w))*.01,sign*(w-f['baseline']),alpha=.25,lw=.6)
 ax[0,0].set(xlabel='Time [µs]',ylabel='Pulse [ADC]',title='Sampled CH1 traces (oriented positive)')
 ax[0,1].hist([f['noise_sigma'] for f in measured],bins=25);ax[0,1].set(xlabel='Baseline noise σ [ADC]',ylabel='Traces')
 if good:
  ax[1,0].hist([f['tau_ns']/1000 for f in good],bins=25);ax[1,0].set(xlabel='Fitted decay τ [µs]',ylabel='Accepted traces')
  ax[1,1].scatter([f['amplitude'] for f in good],[f['tau_ns']/1000 for f in good],s=7);ax[1,1].set(xlabel='Amplitude [ADC]',ylabel='Decay τ [µs]')
 fig.savefig(out/'waveform-analysis.png',dpi=150);plt.close(fig)
 print(json.dumps({'output':str(out),**report},indent=2))
if __name__=='__main__':main()
