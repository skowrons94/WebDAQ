"""Track an anchored photopeak by multiplicative registration of the spectrum.
Reference stays fixed throughout a session. No silent nearest/largest-peak fallback.
An offset or non-linear energy distortion is not guessed from one anchored line.
"""
import numpy as np
from scipy.ndimage import gaussian_filter1d
from scipy.signal import find_peaks
from scipy.optimize import minimize_scalar
from locked_peak import PeakWindow

class SpectrumTracker:
 def __init__(self,window,gain_range=(.4,2.5),max_roi_width=None):
  self.window=window;self.gain_range=gain_range;self.reference=None;self.last_diagnostic={}
  self.max_roi_width=float(max_roi_width)if max_roi_width is not None else None
  if self.max_roi_width is not None and self.max_roi_width<window.roi[1]-window.roi[0]:raise ValueError('ROI cap is smaller than the initial reference window')
 def metadata(self):
  return {**self.window.metadata(),'tracking_version':1,'tracking':'fixed-reference full-spectrum gain registration','gain_range':list(self.gain_range),'max_roi_width':self.max_roi_width,'offset_model':'zero offset; ambiguous or distorted mappings rejected'}
 def set_reference(self,histogram,fit):
  if not self.window.accepted(fit):raise ValueError('Reference peak not reliable')
  self.reference=np.asarray(histogram,dtype=float)[1:-1];self.reference_fit=fit
  self.mu=fit['centroid'];self.step=max(1,self.mu/200);self.grid=np.arange(max(20,self.mu*.25),min(len(self.reference)-10,self.mu*4),self.step)
  self.sigma=max(2,fit['sigma']*.1);self.bg_sigma=max(6,fit['sigma']*4/self.step)
  smooth=gaussian_filter1d(self.reference,self.sigma);self.ref_profile=np.interp(self.grid,np.arange(len(smooth)),smooth)
  self.ref_feature=self._feature(self.ref_profile);self.local=(self.grid>=self.window.roi[0])&(self.grid<=self.window.roi[1])
  positions,_=find_peaks(self.ref_feature,prominence=max(.05,float(self.ref_feature.max())*.2),distance=max(3,int(3*fit['fwhm']/self.step)))
  self.landmark_positions=[int(p) for p in positions if self.ref_feature[p]>.2*self.ref_feature.max() and .5*self.mu<self.grid[p]<3.5*self.mu]
  self.landmarks=len(self.landmark_positions)
 def _feature(self,p):
  q=np.sqrt(np.maximum(p,0)+.25)
  return q-gaussian_filter1d(q,self.bg_sigma)
 @staticmethod
 def _corr(a,b):
  norm=np.linalg.norm(a)*np.linalg.norm(b)
  return float(a@b/norm)if norm>1e-10 else 0.
 def fit(self,histogram):
  if self.reference is None:return self.window.fit(histogram)
  y=np.asarray(histogram,dtype=float)[1:-1]
  if y.shape!=self.reference.shape or np.any(y<0):
   self.last_diagnostic={'accepted':False,'reason':'Incompatible spectrum or histogram reset'};return None
  smooth=gaussian_filter1d(y,self.sigma);x=np.arange(len(y))
  def aligned_feature(g):
   return self._feature(np.interp(self.grid*g,x,smooth,left=0,right=0)*g)
  def measures(g):
   p=np.interp(self.grid*g,x,smooth,left=0,right=0)*g;f=self._feature(p)
   return self._corr(self.ref_feature,f),self._corr(self.ref_feature[self.local],f[self.local])
  gains=np.geomspace(*self.gain_range,181);scores=np.array([measures(g)[0]for g in gains]);indices=list(find_peaks(scores,distance=8)[0])
  indices.extend([0,len(scores)-1]);indices=sorted(set(indices),key=lambda i:scores[i],reverse=True)
  registrations=[]
  for i in indices:
   if len(registrations)>=4:break
   g=float(gains[i])
   if any(abs(np.log(g/r['gain']))<.10 for r in registrations):continue
   if 0<i<len(gains)-1:
    opt=minimize_scalar(lambda z:-measures(z)[0],bounds=(gains[i-1],gains[i+1]),method='bounded');g=float(opt.x)
   global_corr,local_corr=measures(g)
   af=aligned_feature(g);anchor=(self.grid>self.mu*.9)&(self.grid<self.mu*1.1);refamp=max(float(self.ref_feature[anchor].max()),1e-8);amp=max(float(af[anchor].max()),1e-8);supports=[]
   width=max(2,int(self.reference_fit['fwhm']*.3/self.step))
   for pos in self.landmark_positions:
    observed=max(0.,float(af[max(0,pos-width):pos+width+1].max()))/amp
    expected=float(self.ref_feature[pos])/refamp
    supports.append(observed>=.2*expected)
   registrations.append({'gain':g,'shape_correlation':global_corr,'local_correlation':local_corr,'landmarks_supported':sum(supports),'landmarks_required':len(supports)})
  candidates=[]
  for r in registrations:
   if r['shape_correlation']<.60 or r['local_correlation']<.65 or r['landmarks_supported']<r['landmarks_required']:continue
   g=r['gain'];roi=[q*g for q in self.window.roi];width=roi[1]-roi[0]
   if self.max_roi_width is not None and width>self.max_roi_width:
    half=self.max_roi_width/2;roi=[self.mu*g-half,self.mu*g+half];r['roi_limited']=True
   r['fit_roi']=roi;r['fit_roi_width']=roi[1]-roi[0]
   if roi[1]-roi[0]<2.5*self.reference_fit['fwhm']*g:
    r['roi_rejection']='ROI cap cannot contain the expected peak and background';continue
   if not(0<roi[0]<roi[1]<len(y)):continue
   w=PeakWindow(self.mu*g,roi,max(self.window.tolerance*g,self.mu*g*.035));f=w.fit(histogram)
   if not w.accepted(f):continue
   if roi[1]-roi[0]<2.5*f['fwhm']:
    r['roi_rejection']='Fitted peak too broad for the capped ROI';continue
   # A registration must identify a line of compatible relative width, not
   # a narrow statistical spike or the broad continuum shoulder.
   ratio=f['fwhm']/f['centroid']/(self.reference_fit['fwhm']/self.mu)
   if not .4<=ratio<=2:continue
   candidates.append((r,f))
  if not candidates:
   self.last_diagnostic={'accepted':False,'reason':'No reliable matching photopeak','registrations':registrations};return None
  candidates.sort(key=lambda t:t[0]['shape_correlation'],reverse=True);r,f=candidates[0]
  ambiguous=len(candidates)>1 and (self.landmarks<2 or r['shape_correlation']-candidates[1][0]['shape_correlation']<.06)
  tracking={**r,'accepted':not ambiguous,'reason':'Ambiguous spectrum-to-reference match'if ambiguous else'Anchored line matched by spectrum shape','reference_center':self.mu,'predicted_center':self.mu*r['gain'],'matched_center':f['centroid'],'roi':f['roi'],'reference_landmarks':self.landmarks,'alternatives':[a for a,_ in candidates[1:]],'registrations':registrations}
  f['tracking']=tracking;self.last_diagnostic=tracking;return f
 def accepted(self,f):
  if self.reference is None:return self.window.accepted(f)
  return bool(f and f.get('warning')is None and f['net']>=400 and f.get('tracking',{}).get('accepted'))
