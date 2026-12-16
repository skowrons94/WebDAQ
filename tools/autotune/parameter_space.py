"""Legal x724 PHA search coordinates and raw register conversion (UM5407)."""
import numpy as np
class ParameterSpace:
 def __init__(self,initial,extended=False):
  self.shape_reserve=0;self.initial=initial;self.extended=extended;self.control=initial['reg_1180']['value_dec'];self.shift=self.control&63;self.rise=initial['reg_115C']['value_dec']
  if (self.control>>8)&3:raise ValueError('x724 profile: decimation must be disabled for this engine')
  self.names=['reg_115C','reg_1160','reg_1168','reg_1164'];self.origin=[initial[k]['value_dec']for k in self.names]
  self.lo=[max(1,int(v//2))for v in self.origin];self.hi=[min(1023,self.origin[0]*2),min(1023,int(np.ceil(self.origin[1]*1.5))),min(65535,self.origin[2]*2),min(2047,self.origin[1]-1,self.origin[3]*2)];self.discrete=set()
  if extended:
   extra=[('reg_116C',initial['reg_116C']['value_dec'],8,max(100,initial['reg_116C']['value_dec']*2)),('smoothing_exp',int(np.log2(initial['reg_1154']['value_dec'])),0,5),('reg_1174',initial['reg_1174']['value_dec'],1,63),('reg_1158',initial['reg_1158']['value_dec'],1,min(255,max(30,initial['reg_1158']['value_dec']*2))),('peak_mean',(self.control>>12)&3,0,3),('baseline_mean',(self.control>>20)&7,3,5)]
   for name,value,lo,hi in extra:
    self.names.append(name);self.origin.append(value);self.lo.append(min(lo,value));self.hi.append(max(hi,value))
    if name in ['smoothing_exp','peak_mean','baseline_mean']:self.discrete.add(len(self.names)-1)
  self.origin=np.array(self.origin,dtype=float);self.lo=np.array(self.lo,dtype=float);self.hi=np.array(self.hi,dtype=float)
  if np.any(self.hi<=self.lo):raise ValueError('Degenerate parameter bounds')
  self.register_names=['reg_115C','reg_1160','reg_1168','reg_1164','reg_1180']+(['reg_116C','reg_1154','reg_1174','reg_1158']if extended else[])
 def configure(self,config):
  """Freeze unchecked coordinates and apply validated raw-register bounds."""
  enabled=config.get('enabled',self.names);bounds=config.get('bounds',{})
  if not enabled or set(enabled)-set(self.names):raise ValueError('Select at least one supported search parameter')
  for i,name in enumerate(self.names):
   if name not in enabled:self.lo[i]=self.hi[i]=self.origin[i]
   elif name in bounds:
    low,high=bounds[name]
    if not(float(low).is_integer()and float(high).is_integer()and low<=self.origin[i]<=high and low<high):raise ValueError('Bounds must contain the initial value and allow variation: '+name)
    self.lo[i]=low;self.hi[i]=high
  self.enabled=[name for i,name in enumerate(self.names)if self.hi[i]>self.lo[i]]
 def encode(self,v):return ((np.asarray(v)-self.lo)/np.where(self.hi>self.lo,self.hi-self.lo,1)).tolist()
 def values(self,v):
  d=dict(zip(self.names,map(int,v)));ctrl=(self.control&~63)|int(np.clip(self.shift+round(np.log2(d['reg_115C']/self.rise)),0,63))
  if self.extended:
   d['reg_1154']=2**d.pop('smoothing_exp');ctrl=(ctrl&~(3<<12))|(d.pop('peak_mean')<<12);ctrl=(ctrl&~(7<<20))|(d.pop('baseline_mean')<<20)
  d['reg_1180']=ctrl;return d
 def legal(self,v):
  v=np.asarray(v);d=self.values(v);mean=[1,4,16,64][(d['reg_1180']>>12)&3]
  return bool(np.all(v>=self.lo)and np.all(v<=self.hi)and mean<=d['reg_1164']<d['reg_1160']and d['reg_115C']+d['reg_1160']<=1500 and 2*d['reg_115C']+d['reg_1160']+2*self.initial['reg_1138']['value_dec']+self.shape_reserve<=2*self.initial['reg_8020']['value_dec'])
 def coordinates(self,v):
  for i in range(len(self.names)):
   if self.hi[i]<=self.lo[i]:continue
   for step in [-1,1]:
    q=np.array(v,dtype=float);q[i]=q[i]+step if i in self.discrete else q[i]*(1+.25*step);yield q
