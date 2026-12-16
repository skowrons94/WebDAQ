"""Noise-aware Matérn GP expected improvement with a learned feasibility penalty."""
import numpy as np
from scipy.linalg import cho_factor,cho_solve
from scipy.special import ndtr

def kernel(a,b,length=.3):
 r=np.sqrt(np.sum(((a[:,None,:]-b[None,:,:])/length)**2,axis=2));z=np.sqrt(5)*r
 return (1+z+z*z/3)*np.exp(-z)

def acquisition(x,observations):
 """Return EI, uncertainty and feasibility; low objective means better FWHM %."""
 good=[o for o in observations if o.get('valid')]
 if not good:return np.ones(len(x)),np.ones(len(x)),np.ones(len(x))*.5
 a=np.array([o['x']for o in good]);y=np.array([o['objective']for o in good]);noise=np.array([o['error']for o in good]);mean=float(np.mean(y));scale=max(float(np.std(y)),.5)
 ky=kernel(a,a)+np.diag((noise/scale)**2+.02);cf=cho_factor(ky,lower=True);cross=kernel(x,a);mu=mean+scale*(cross@cho_solve(cf,(y-mean)/scale));var=np.maximum(1e-8,1-np.sum(cross*cho_solve(cf,cross.T).T,axis=1));sd=scale*np.sqrt(var)
 best=float(np.min(y));delta=best-mu-.05;z=delta/sd;ei=delta*ndtr(z)+sd*np.exp(-z*z/2)/np.sqrt(2*np.pi)
 allx=np.array([o['x']for o in observations]);labels=np.array([float(o.get('valid',False))for o in observations]);w=np.exp(-np.sum((x[:,None,:]-allx[None,:,:])**2,axis=2)/(.18**2));feas=(1+w@labels)/(2+w.sum(axis=1))
 return ei*feas,sd,feas
