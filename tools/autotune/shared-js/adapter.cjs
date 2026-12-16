const fs=require('fs');const m=require('./trace-metrics.js');const g=require('./guide.js');const p=require('./peak-fit.js');const a=JSON.parse(fs.readFileSync(0,'utf8'));let result;
if(a.op==='input'){
 const x=a.samples;const base=x.slice(0,80).reduce((s,v)=>s+v,0)/80;
 const negative=base-Math.min(...x)>Math.max(...x)-base;
 result={...m.inputMetrics(x,{preSamples:a.preSamples??100,adcMax:16383,negative}),observedNegative:negative};
}else if(a.op==='trap')result=m.trapezoidMetrics(a.samples,{preSamples:a.preSamples??100,sampleNs:10,riseNs:a.riseNs,flatNs:a.flatNs});
else if(a.op==='guide')result=g.steps.map(s=>({id:s.id,title:s.title,...s.check(a.status)}));
else if(a.op==='fit'){const y=a.histogram;const x=Array.from(y,(_,i)=>i+.5);result=p.fitPeak(x,y,a.lo,a.hi,{tail:true});if(result&&a.curve){const step=Math.max(1,Math.ceil((a.hi-a.lo)/500));result.curve=[];for(let xx=Math.ceil(a.lo-.5)+.5;xx<=a.hi;xx+=step)result.curve.push({x:xx,model:result.model(xx)/result.groupFactor,background:result.background(xx)/result.groupFactor});}}
else if(a.op==='peaks'){
 const y=a.histogram;const x=Array.from(y,(_,i)=>i+.5);result=p.findPeaks(x,y).map(q=>({candidate:q,fit:p.fitPeak(x,y,Math.max(1,q.x-2*q.fwhm),q.x+2*q.fwhm)}));
}else throw new Error('Unsupported measurement');
process.stdout.write(JSON.stringify(result));
