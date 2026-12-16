"""Physical acquisition guards. Low-energy continuum is diagnostic only."""
def stop_reason(quality,events):
 if quality.get('lost_rate',0)>0:return 'Events lost during acquisition'
 if quality.get('satu_rate',0)>0:return 'Board reported saturation'
 if events>=200 and quality.get('edge',0)>.01:return 'Abnormal accumulation at the upper end of the spectrum'
 return None

def write_settings(client,values,expected,online=False):
 for key,value in values.items():
  # Structural format selection is saved for start/configure, never sent through
  # the online-safe register endpoint, even while the run is stopped.
  live=bool(online and key!='reg_8000')
  result=client.get('/digitizer/0/setting/'+key,{'value':int(value),'online':live})
  if not result.get('saved'):raise RuntimeError('Parameter was not saved: '+key)
  expected[key]=int(value)
  if live and not result.get('written'):raise RuntimeError('Parameter was saved but not applied: '+key+'; '+result.get('reason',''))


def single_trace_config(value):
 """x724 dual trace halves the sampled trace and is not supported by this scorer."""
 return int(value)&~(1<<11)
