"""Atomic live fit snapshots, consumed without re-fitting by the dashboard."""
import json
import math
from pathlib import Path
import time

def atomic(path,data):
 path=Path(path);temp=path.with_suffix('.tmp');temp.write_text(json.dumps(data,allow_nan=False));temp.replace(path)

def publish(folder,live,histogram,fit,roi=None):
 folder=Path(folder)
 data=dict(version=1,updated_at=time.time(),live=live,fit=fit,roi=(fit or{}).get('roi')or roi,histogram=histogram.tolist()if hasattr(histogram,'tolist')else list(histogram))
 atomic(folder/'live-fit.json',data);atomic(folder/'live-status.json',live)

def view(folder):
 folder=Path(folder)
 try:data=json.loads((folder/'live-fit.json').read_text())
 except (OSError,ValueError):return dict(available=False,spectrum=[],roi=[],fit=None,live={})
 try:live=json.loads((folder/'live-status.json').read_text())
 except (OSError,ValueError):live=data['live']
 if live.get('label',live.get('phase'))!=data['live'].get('label',data['live'].get('phase')):
  return dict(available=False,spectrum=[],roi=[],fit=None,live=live,reason='The current phase is not an energy measurement; waiting for the next spectrum')
 hist=data.get('histogram',[])[1:-1];f=data.get('fit')or{};bounds=data.get('roi')or[0,min(len(hist),4000)];spectrum=[];roi=[]
 step=max(1,len(hist)//1500)
 for i in range(0,len(hist),step):spectrum.append(dict(x=i+.5,y=sum(hist[i:i+step])))
 curve=f.get('curve')or[]
 if curve:
  for p in curve:
   i=int(p['x'])
   if not 0<=i<len(hist):continue
   model=p.get('model');background=p.get('background');y=hist[i]
   residual=(y-model)/math.sqrt(max(model,1))if isinstance(model,(int,float))and math.isfinite(model)else None
   roi.append(dict(x=p['x'],y=y,model=model,background=background,residual=residual))
 else:
  for i in range(max(0,int(bounds[0])),min(len(hist),int(bounds[1])+1)):roi.append(dict(x=i+.5,y=hist[i]))
 return dict(available=True,updated_at=data['updated_at'],age_s=max(0,time.time()-data['updated_at']),live=live,fit=f or None,bounds=bounds,spectrum=spectrum,roi=roi)
