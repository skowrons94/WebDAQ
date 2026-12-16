"""Restore bounded optimizer observations after a fresh reference, never stale spectra as new data."""
import json
from pathlib import Path
import re
import shutil
import numpy as np

def load(path):return json.loads(Path(path).read_text())
def next_trial(rows):
 return max([int(m[1])for r in rows if (m:=re.fullmatch(r'(?:memory_)*trial_(\d+)',r.get('label','')))],default=0)
def origin(folder):
 folder=Path(folder);return load(folder/'search-origin.json'if(folder/'search-origin.json').exists()else folder/'initial-config.json')
def import_history(source,destination,rows,space):
 source=Path(source);destination=Path(destination);imported=0
 for row in rows:
  if row.get('label')=='reference':continue
  vector=np.asarray(row.get('parameters',[]))
  if len(vector)!=len(space.names)or np.any(vector<space.lo)or np.any(vector>space.hi):raise ValueError('Historical parameter outside restored search bounds')
  label='memory_'+row['label']
  if not re.fullmatch(r'[A-Za-z0-9_-]+',label):raise ValueError('Invalid historical label')
  item={**row,'label':label,'x':space.encode(vector),'memory_source':source.name}
  for suffix in ['-hist.json','-wave.json','-noise-traces.npz','-shape-traces.npz']:
   old=source/(row['label']+suffix)
   if old.is_file():shutil.copy2(old,destination/(label+suffix))
  yield item

def gain_compatible(old_reference,new_reference,old_hist,new_hist):
 """Permit small gain drift only when fixed-spectrum registration identifies the line."""
 from locked_peak import PeakWindow
 from spectrum_tracker import SpectrumTracker
 old=old_reference['fit'];new=new_reference['fit'];roi=old['roi']
 window=PeakWindow(old['centroid'],roi,min(150,(roi[1]-roi[0])/3));tracker=SpectrumTracker(window)
 tracker.set_reference(old_hist,old);matched=tracker.fit(new_hist);diag=tracker.last_diagnostic
 accepted=bool(matched and tracker.accepted(matched) and abs(new['centroid']/old['centroid']-1)<.10 and diag.get('shape_correlation',0)>.90 and diag.get('local_correlation',0)>.90 and abs(matched['centroid']-new['centroid'])<.25*new['fwhm'])
 return accepted,diag
