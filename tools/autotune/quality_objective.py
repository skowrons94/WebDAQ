"""Balanced acquisition quality. Low-energy counts alone are NOT classified as noise."""
import math
import numpy as np

def trace_quality(waves):
 snr=[];sigma=[];clipped=0
 for w in waves:
  x=np.asarray(w,dtype=float)
  if len(x)<100:continue
  b=float(np.median(x[:80]));s=max(.5,float(1.4826*np.median(np.abs(x[:80]-b))));a=float(np.max(np.abs(x-b)));snr.append(a/s);sigma.append(s);clipped+=int(np.min(x)<=0 or np.max(x)>=16383)
 n=len(snr);bad=sum(x<8 for x in snr)
 return dict(traces=n,low_snr_traces=bad,low_snr_pct=100*bad/n if n else None,low_snr_error_pct=100*math.sqrt((bad+.5)*(n-bad+.5)/((n+1)**2*(n+2)))if n else None,baseline_sigma=float(np.median(sigma))if n else None,clipped_traces=clipped)

def balanced_quality(fit,hist,elapsed,rates,waves,reference=None):
 h=np.asarray(hist);total=float(h.sum());event_rate=total/max(elapsed,1);pu=float(np.mean([r.get('pileup_rate',0)for r in rates]))if rates else 0;lost=max([r.get('lost_rate',0)for r in rates],default=0);satu=max([r.get('satu_rate',0)for r in rates],default=0);pu_pct=100*pu/max(event_rate,1e-8);t=trace_quality(waves);mu=fit['centroid']if fit else 1
 low_lo=max(16,int(.02*mu));low_hi=max(low_lo+1,int(.1*mu));low_n=int(h[1:-1][low_lo:low_hi].sum());zero_pct=100*float(h[1])/max(total,1)
 q=dict(event_rate=event_rate,pileup_rate=pu,pileup_pct=pu_pct,lost_rate=lost,satu_rate=satu,zero_bin_pct=zero_pct,low_energy_band=[low_lo,low_hi],low_energy_counts=low_n,low_energy_rate=low_n/max(elapsed,1),**t)
 if not fit:return q,None,None,False
 peak_rate=fit['net']/max(elapsed,1);q['peak_net_rate']=peak_rate;efficiency_ok=True
 if reference:
  ref_rate=reference['peak_net_rate'];q['relative_peak_efficiency']=peak_rate/max(ref_rate,1e-8);err=math.sqrt(max(fit['net'],1)/max(elapsed,1)**2+reference.get('peak_rate_error',0)**2);efficiency_ok=not(peak_rate<.85*ref_rate and ref_rate-peak_rate>3*err)
 q['peak_rate_error']=math.sqrt(max(fit['net'],1))/max(elapsed,1);q['peak_efficiency_ok']=efficiency_ok
 # Penalties in resolution percentage points; FWHM remains the main term.
 penalty=.05*pu_pct+.02*(t['low_snr_pct']or 0)+.05*zero_pct;score=fit['resolution_pct']+penalty
 pu_err=100*math.sqrt(max(pu*elapsed,1))/max(total,1);noise_err=t['low_snr_error_pct']or 0;score_err=math.sqrt(fit['resolution_err_pct']**2+(.05*pu_err)**2+(.02*noise_err)**2)
 q['quality_penalty']=penalty;q['score']=score;q['score_error']=score_err
 return q,score,score_err,bool(efficiency_ok and pu_pct<=10 and lost==0 and satu==0 and t['clipped_traces']==0 and t['traces']>=5)
