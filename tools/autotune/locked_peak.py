"""Fit a user-selected line in a fixed ROI; never relocate to another maximum."""
import json,subprocess,math
from pathlib import Path
class PeakWindow:
 def __init__(self,center=700,roi=(600,800),tolerance=30):
  self.center=float(center);self.roi=list(map(float,roi));self.tolerance=float(tolerance)
  if not(0<self.roi[0]<self.center<self.roi[1]<32768 and 0<self.tolerance<(self.roi[1]-self.roi[0])/2):raise ValueError('Invalid peak window')
 def fit(self,histogram):
  a={'op':'fit','histogram':list(map(int,histogram[1:-1])),'lo':self.roi[0],'hi':self.roi[1],'curve':True}
  result=json.loads(subprocess.check_output(['node',str(Path(__file__).parent/'shared-js/adapter.cjs')],input=json.dumps(a).encode()))
  if result:
   result['roi']=self.roi;result['resolution_pct']=100*result['fwhm']/result['centroid'];result['resolution_err_pct']=result['resolution_pct']*math.hypot(result['fwhmErr']/result['fwhm'],result['centroidErr']/result['centroid'])
  return result
 def accepted(self,f):
  return bool(f and f.get('warning')is None and f.get('roi')==self.roi and abs(f['centroid']-self.center)<=self.tolerance and f['net']>=400)
 def metadata(self):return {'nominal_center':self.center,'roi':self.roi,'center':[self.center-self.tolerance,self.center+self.tolerance],'continuum_warning':'always reject'}
# Preserve historical callers/tests; the adaptive agent selects its explicit window.
_default=PeakWindow()
def fit(histogram):return _default.fit(histogram)
def accepted(f):return _default.accepted(f)
