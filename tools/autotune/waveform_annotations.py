"""Saved input and an explicitly approximate trapezoid with nominal x724 timing."""
import numpy as np
import matplotlib.pyplot as plt

def timing_figure(observation,wave,registers):
 values=registers;dt=.01;pre=2*values.get('reg_1138',0);t0=pre*dt;k=values.get('reg_115C',0);flat=values.get('reg_1160',0);peak=values.get('reg_1164',0);tau=values.get('reg_1168',0);control=values.get('reg_1180',0);mean=[1,4,16,64][(control>>12)&3];hold=values.get('reg_1174',0)*.08;phold=values.get('reg_1178',0)*.08
 data=np.asarray(wave.get('fArray',[])[1:-1],dtype=float);fig,axs=plt.subplots(2,1,figsize=(11.69,8.27),layout='constrained');fig.suptitle(f"{observation['label']} · recorded waveform and nominal x724 timings",fontsize=13)
 if len(data)<=100 or wave.get('fName')=='no_data':
  for ax in axs:ax.text(.5,.5,'Waveform unavailable for this measurement',ha='center',transform=ax.transAxes)
  return fig
 x=np.arange(len(data))*dt;base=float(np.median(data[:min(80,len(data))]));signal=data-base
 if abs(signal.min())>abs(signal.max()):signal=-signal
 axs[0].plot(x,data,lw=.7,color='tab:blue',label='Recorded input (ADC / configured probe)');axs[0].axhline(base,color='gray',ls=':',label='Baseline');axs[0].axvspan(0,min(t0,x[-1]),alpha=.12,color='cyan',label=f'Nominal pretrigger: {pre} samples');axs[0].axvspan(t0,t0+hold,alpha=.15,color='tab:red',label=f'Trigger hold-off: {hold:.3g} µs');axs[0].axvline(t0,color='black',ls='--',lw=.8,label='Pretrigger reference (not a measured trigger)');axs[0].set(xlabel='Time from record start [µs]',ylabel='ADC codes',title='Actual recorded waveform');axs[0].legend(fontsize=8,loc='upper right')
 if k>0 and tau>0:
  # Linear pole-zero + moving-window difference, used only as a visual model.
  z=signal+np.cumsum(signal)/tau;s=np.r_[0,np.cumsum(z)];idx=np.arange(len(z))+1;moving=s[idx]-s[np.maximum(0,idx-k)];delay=k+flat;old=np.r_[np.zeros(delay),moving][:len(moving)] if delay<len(moving) else np.zeros(len(moving));trap=(moving-old)/k;norm=max(float(np.max(np.abs(trap))),1e-12);trap/=norm
  axs[1].plot(x,trap,color='tab:purple',lw=.8,label='Offline reconstructed trapezoid (normalized)')
  a=t0+k*dt;b=a+flat*dt;end=a+peak*dt;start=end-mean*dt
  axs[1].axvspan(t0,a,color='tab:purple',alpha=.1,label=f'Rise time: {k*dt:.3g} µs');axs[1].axvspan(a,b,color='gold',alpha=.2,label=f'Flat top: {flat*dt:.3g} µs');axs[1].axvspan(start,end,color='green',alpha=.3,label=f'Nominal readout: average of {mean} samples');axs[1].axvline(end,color='green',ls='--',lw=.8,label=f'Peaking: {peak*dt:.3g} µs from flat-top start')
  mask=(x>=start)&(x<=end)
  if np.any(mask):axs[1].hlines(float(np.mean(trap[mask])),max(start,x[0]),min(end,x[-1]),color='green',lw=2)
  axs[1].axvspan(b,b+phold,color='tab:orange',alpha=.12,label=f'Peak hold-off: {phold:.3g} µs');axs[1].axvline(t0,color='black',ls='--',lw=.8);axs[1].set(xlabel='Time from record start [µs]',ylabel='Reconstructed amplitude [a.u.]',title=f"Nominal height window · configured decay {tau*dt:.3g} µs · SHF {control&63}");axs[1].legend(fontsize=7,loc='upper right',ncol=2)
 else:axs[1].text(.5,.5,'Invalid rise/decay: trapezoid cannot be reconstructed',ha='center',transform=axs[1].transAxes)
 fig.text(.01,.012,'Illustrative model, not a bit-exact firmware reconstruction. The reference comes from pretrigger timing, not a measured trigger.\nThe displayed averaging window is nominal; exact FPGA readout timing requires the digital Peaking probe.\nThe RC-CR2 threshold is not an ADC waveform threshold.',fontsize=7)
 fig.set_layout_engine(None);fig.subplots_adjust(left=.08,right=.98,bottom=.17,top=.89,hspace=.42)
 return fig


def real_probe_figure(wave,registers,tau,source):
 dt=.01;w=np.asarray(wave);pre=2*registers.get('reg_1138',0);t0=pre*dt;k=registers.get('reg_115C',0)*dt;flat=registers.get('reg_1160',0)*dt;peak=registers.get('reg_1164',0)*dt;mean=[1,4,16,64][(registers.get('reg_1180',0)>>12)&3];end=t0+k+peak;start=end-mean*dt
 fig,ax=plt.subplots(figsize=(11.69,8.27));fig.subplots_adjust(bottom=.22,top=.86);ax.plot(np.arange(len(w))*dt,w,lw=.8,label='Actual recorded FPGA trapezoid probe');ax.axvline(t0,color='black',ls='--',label='Pretrigger reference (not a measured trigger)');ax.axvspan(t0,t0+k,color='purple',alpha=.1,label=f'Rise {k:g} µs');ax.axvspan(t0+k,t0+k+flat,color='gold',alpha=.2,label=f'Flat top {flat:g} µs');ax.axvspan(start,end,color='green',alpha=.3,label=f'Nominal readout: {mean} samples');ax.axvline(end,color='green',ls='--');ax.set(xlabel='Time in record [µs]',ylabel='FPGA probe codes (independent scale)',title=f'Actual FPGA probe · Decay {tau*.01:g} µs · {source}');ax.legend(fontsize=9);fig.text(.03,.07,'Example from a separate historical guided session. The FPGA trapezoid is measured, but timing overlays are nominal.\nWithout a digital Peaking probe, these overlays do not establish FPGA latency.',fontsize=9);return fig


def trigger_diagnostic_figure(wave,registers):
 """Evidence panel: missing probes remain empty, never fabricated."""
 data=np.asarray(wave.get('fArray',[])[1:-1],dtype=float)
 x=np.arange(len(data))*.01;nominal=2*registers.get('reg_1138',0)*.01
 fig,axs=plt.subplots(5,1,figsize=(11.69,8.27),sharex=True)
 fig.subplots_adjust(left=.1,right=.97,top=.88,bottom=.24,hspace=.35)
 fig.suptitle('Where does triggering occur? Available evidence and required probes',fontsize=15)
 if len(data):
  axs[0].plot(x,data,lw=.7);axs[0].axvline(nominal,color='black',ls='--',label='Pretrigger reference; not a measured trigger');axs[0].legend(fontsize=8)
 axs[0].set_ylabel('Input\n[recorded codes]')
 for ax,name,note in zip(axs[1:],['RC-CR²','Digital Trigger','FPGA trapezoid','Digital Peaking'],[
 'Not recorded with this event: delay and discrimination cannot be measured.',
 'Not recorded: actual trigger time cannot be determined.',
 'Not recorded with this event; separate examples appear in the appendix.',
 'Not recorded: energy readout start and end were not measured.']):
  ax.set_ylabel(name,fontsize=8);ax.text(.02,.5,note,transform=ax.transAxes,va='center',fontsize=9);ax.set_yticks([])
 axs[-1].set_xlabel('Time in record [µs; 10 ns/sample]')
 fig.text(.05,.04,'The panels describe probes required from the same event. Missing probes are not simulated.\nFilter latency may delay triggering, but this figure does not measure that latency. Input polarity is preserved.\nAnalog probes may require separate runs; distinct events must not be presented as one common event.',fontsize=9)
 return fig
