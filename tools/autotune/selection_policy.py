"""Keep the best valid measured score; significance is descriptive only."""
import math

def decision(reference, validation):
 if not validation or not validation.get('valid') or not validation.get('target_reached',True):return False,False
 values=[reference.get('objective'),validation.get('objective')]
 if not all(isinstance(v,(int,float)) and math.isfinite(v) for v in values):return False,False
 retained=values[1]<values[0]
 errors=[reference.get('error'),validation.get('error')]
 confirmed=retained and all(isinstance(e,(int,float)) and math.isfinite(e) and e>=0 for e in errors) and values[1]+2*math.hypot(*errors)<values[0]
 return bool(retained),bool(confirmed)
