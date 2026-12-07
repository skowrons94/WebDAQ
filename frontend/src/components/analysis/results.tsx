'use client'

import { memo, useEffect, useMemo, useRef, useState } from 'react'
import { tickNumber } from '@/lib/chart-format'
import { ResponsiveContainer, LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, Legend, ScatterChart, Scatter, ErrorBar, ReferenceArea } from 'recharts'
import { AnalysisResult, AnalysisPlot } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { download } from './graph'
import { HelpTooltip } from '@/components/ui/tooltip'

type ROI = { id: string; label: string; min: number; max: number }
type ROIProps = { roiNodes: ROI[]; onROI: (id: string, min: number, max: number) => void }
// Series colours are the theme's chart tokens, so both themes work.
const colors = [1, 2, 3, 4, 5].map(n => `hsl(var(--chart-${n}))`)
const axis = { stroke: 'hsl(var(--muted-foreground))', tick: { fill: 'hsl(var(--muted-foreground))' } }
const grid = 'hsl(var(--border))'
const tooltip = { contentStyle: { background: 'hsl(var(--popover))', border: '1px solid hsl(var(--border))', color: 'hsl(var(--popover-foreground))' } }
function csv(plot: AnalysisPlot) {
  if (plot.kind !== 'histogram') return 'run,x,y,error\n' + plot.points.map(p => [p.run, p.x, p.y, p.error].join(',')).join('\n')
  return 'run,bin_low_keV,bin_high_keV,counts,error\n' + plot.series.flatMap(s => s.counts.map((n, i) => [s.run, plot.edges[i], plot.edges[i + 1], n, Math.sqrt(s.variance?.[i] ?? Math.max(0,n))].join(','))).join('\n')
}

const ONE_COLOUR_KEY = 'analysis-one-colour'
/** "One colour": every run drawn alike (the legend then has nothing to tell). */
function useOneColour(): [boolean, (on: boolean) => void] {
  const [on, setOn] = useState(false)
  useEffect(() => { try { setOn(localStorage.getItem(ONE_COLOUR_KEY) === '1') } catch { /* not kept */ } }, [])
  return [on, (v: boolean) => { setOn(v); try { localStorage.setItem(ONE_COLOUR_KEY, v ? '1' : '0') } catch { /* not kept */ } }]
}

const Plot = memo(function Plot({ plot, roiNodes, onROI, oneColour }: { plot: AnalysisPlot; oneColour: boolean } & ROIProps) {
  const element = useRef<HTMLElement>(null)
  const [visible, setVisible] = useState(false)
  useEffect(() => {
    const observer = new IntersectionObserver(([entry]) => setVisible(entry.isIntersecting), { rootMargin: '200px' })
    if (element.current) observer.observe(element.current)
    return () => observer.disconnect()
  }, [])
  const [target, setTarget] = useState('')
  const [selection, setSelection] = useState<[number,number] | null>(null)
  const [dragging, setDragging] = useState(false)
  const roi = roiNodes.find(n => n.id === target)
  const updateDrag = (event: { activeLabel?: string | number } | null, start = false) => {
    if (!roi || !event || event.activeLabel === undefined) return
    const x = Number(event.activeLabel)
    if (!Number.isFinite(x)) return
    if (start) { setDragging(true); setSelection([x,x]) }
    else if (dragging) setSelection(prev => prev ? [prev[0],x] : null)
  }
  const finish = () => {
    if (dragging && selection && selection[0] !== selection[1]) onROI(target, Math.min(...selection), Math.max(...selection))
    setDragging(false); setSelection(null)
  }
  const data = useMemo(() => !visible ? [] : plot.kind === 'histogram' ? plot.edges.slice(0, -1).map((edge, i) => ({
    energy: (edge + plot.edges[i + 1]) / 2, fit: plot.fit?.[i],
    ...Object.fromEntries(plot.series.map(s => [`Run ${s.run}`, s.counts[i]])),
  })) : plot.points, [plot, visible])
  return <article ref={element} className="rounded-lg border bg-background p-3 space-y-2">
    <div className="flex items-center justify-between gap-2"><h3 className="font-medium text-sm">{plot.title}</h3>
      <Button size="sm" variant="ghost" onClick={() => download(`${plot.node}.csv`, csv(plot), 'text/csv')}>CSV</Button></div>
    {plot.kind === 'histogram' && roiNodes.length > 0 && <div className="space-y-1"><select aria-label={`ROI destination for ${plot.title}`} className="w-full text-xs rounded border bg-background p-1.5" value={target} onChange={e => setTarget(e.target.value)}><option value="">Select ROI node to edit…</option>{roiNodes.map(n => <option key={n.id} value={n.id}>{n.label} · {n.id}</option>)}</select>{roi && <div className="flex items-center gap-2 text-xs"><input aria-label={`ROI minimum for ${plot.title}`} className="min-w-0 w-1/2 border rounded bg-background p-1" type="number" value={roi.min} onChange={e => { const n=Number(e.target.value); if(e.target.value && n < roi.max) onROI(roi.id,n,roi.max) }} /><span>–</span><input aria-label={`ROI maximum for ${plot.title}`} className="min-w-0 w-1/2 border rounded bg-background p-1" type="number" value={roi.max} onChange={e => {const n=Number(e.target.value); if(e.target.value && n > roi.min) onROI(roi.id,roi.min,n)}} /><HelpTooltip content="Drag across the spectrum or enter bounds."><button type="button" aria-label="ROI selection help" className="text-muted-foreground underline decoration-dotted underline-offset-4">keV</button></HelpTooltip></div>}</div>}
    <div className={`h-64 w-full text-xs ${roi ? 'cursor-crosshair select-none' : ''}`}>
      {visible && <ResponsiveContainer width="100%" height="100%">
        {plot.kind === 'histogram' ? <LineChart data={data} margin={{ top: 8, right: 16, bottom: 20, left: 0 }} onMouseDown={e => updateDrag(e,true)} onMouseMove={e => updateDrag(e)} onMouseUp={finish} onMouseLeave={() => {setDragging(false);setSelection(null)}}>
          <CartesianGrid strokeDasharray="3 3" stroke={grid} />
          <XAxis {...axis} dataKey="energy" type="number" domain={['dataMin', 'dataMax']} label={{ value: 'Energy (keV)', position: 'bottom', offset: 0 }} tickFormatter={tickNumber} />
          <YAxis {...axis} width={42} /><Tooltip {...tooltip} />{!oneColour && <Legend verticalAlign="top" height={28} />}
          {plot.series.map((s, i) => <Line key={s.run} dataKey={`Run ${s.run}`} type="step" stroke={colors[oneColour ? 0 : i % colors.length]} dot={false} isAnimationActive={false} />)}
          {plot.fit && <Line dataKey="fit" name="Fit" stroke="hsl(var(--foreground))" strokeDasharray="4 2" dot={false} isAnimationActive={false} />}
          {roi && <ReferenceArea x1={selection ? Math.min(...selection) : roi.min} x2={selection ? Math.max(...selection) : roi.max} fill="hsl(var(--primary))" fillOpacity={0.16} />}
        </LineChart> : plot.kind === 'time' ? <TimeChart plot={plot} oneColour={oneColour} /> : <ScatterChart margin={{ top: 8, right: 16, bottom: 20, left: 0 }}>
          <CartesianGrid strokeDasharray="3 3" stroke={grid} />
          <XAxis {...axis} dataKey="x" type="number" name={plot.x_label} domain={['auto', 'auto']} label={{ value: plot.x_label, position: 'bottom', offset: 0 }} tickFormatter={tickNumber} />
          <YAxis {...axis} dataKey="y" type="number" name={plot.y_label} width={48} tickFormatter={tickNumber} />
          <Tooltip content={({ active, payload }) => { const p = payload?.[0]?.payload; return active && p ? <div className="border rounded bg-popover text-popover-foreground p-2">Run {p.run}<br />{plot.x_label}: {p.x.toPrecision(6)}<br />{plot.y_label}: {p.y.toPrecision(6)} ± {p.error.toPrecision(3)}</div> : null }} />
          <Scatter data={data} fill={colors[0]} isAnimationActive={false}><ErrorBar dataKey="error" direction="y" width={4} stroke={colors[0]} /></Scatter>
        </ScatterChart>}
      </ResponsiveContainer>}
    </div>
  </article>
}, (a,b) => a.plot === b.plot && a.onROI === b.onROI && a.oneColour === b.oneColour && JSON.stringify(a.roiNodes) === JSON.stringify(b.roiNodes))

export const Results = memo(function Results({ result, stale, ...roiProps }: { result: AnalysisResult | null; stale: boolean } & ROIProps) {
  const [tab, setTab] = useState('charts')
  const [oneColour, setOneColour] = useOneColour()
  const manyRuns = !!result?.plots.some(p => p.kind === 'histogram' ? p.series.length > 1 : p.kind === 'time' && new Set(p.points.map(q => q.run)).size > 1)
  return <div className="space-y-4">
    <div className="flex items-center justify-between"><h2 className="font-semibold">Results</h2>
      {result && <Button variant="outline" size="sm" onClick={() => download('analysis-results.json', JSON.stringify(result, null, 2))}>Export</Button>}</div>
    {stale && result && <p className="text-xs text-warning">Changed — run again.</p>}
    {!!result?.warnings?.length && <div role="status" className="rounded-lg border border-warning/40 bg-warning/10 p-3 text-xs text-warning"><p className="font-medium">Check before using these results</p><ul className="mt-1 list-disc space-y-1 pl-4">{result.warnings.map(w => <li key={w} className="break-words">{w}</li>)}</ul></div>}
    <div className="flex flex-wrap items-center gap-1">{['charts', 'summary', 'raw'].map(t => <Button key={t} size="sm" variant={tab === t ? 'secondary' : 'ghost'} onClick={() => setTab(t)}>{t[0].toUpperCase() + t.slice(1)}</Button>)}
      {tab === 'charts' && manyRuns && <label className="ml-auto flex items-center gap-1.5 text-xs text-muted-foreground"><input type="checkbox" className="h-3.5 w-3.5 accent-primary" checked={oneColour} onChange={e => setOneColour(e.target.checked)} />One colour</label>}</div>
    {!result ? <p className="text-sm text-muted-foreground py-4">No results yet.</p> : <>
      {tab === 'charts' && (result.plots.length ? result.plots.slice().reverse().map(p => <Plot key={p.node} plot={p} oneColour={oneColour} {...roiProps} />) : <p className="text-sm text-muted-foreground">Add a plot node.</p>)}
      {tab === 'summary' && <>{Object.entries(result.nodes).map(([id, values]) => <NodeSummary key={id} id={id} values={values} />)}<ul className="text-xs text-muted-foreground space-y-2">{result.notes.map(note => <li key={note}>{note}</li>)}</ul></>}
      {tab === 'raw' && <JsonPreview value={result} />}
    </>}
  </div>
}, (a,b) => a.result === b.result && a.stale === b.stale && a.onROI === b.onROI && JSON.stringify(a.roiNodes) === JSON.stringify(b.roiNodes))

// Dense current traces use paths, avoiding one SVG marker and error bar per sample.
// Nonzero uncertainties are still drawn for binned rate/yield data.
const TimeChart = memo(function TimeChart({ plot, oneColour = false, ...size }: { plot: Exclude<AnalysisPlot, {kind: 'histogram'}>; oneColour?: boolean; width?: number; height?: number }) {
  const { data, runs, errors } = useMemo(() => {
    const rows = new Map<number, Record<string, number>>()
    const runs = Array.from(new Set(plot.points.map(p => p.run)))
    const errors = new Set<number>()
    for (const p of plot.points) {
      const row = rows.get(p.x) || { x: p.x }
      row[`run${p.run}`] = p.y; row[`error${p.run}`] = p.error
      if (p.error > 0) errors.add(p.run)
      rows.set(p.x, row)
    }
    return { data: Array.from(rows.values()).sort((a,b) => a.x-b.x), runs, errors }
  }, [plot])
  return <LineChart {...size} data={data} margin={{top:8,right:16,bottom:20,left:0}}>
    <CartesianGrid strokeDasharray="3 3" stroke={grid} />
    <XAxis {...axis} dataKey="x" type="number" domain={['dataMin','dataMax']} label={{value:plot.x_label,position:'bottom',offset:0}} tickFormatter={tickNumber} />
    <YAxis {...axis} width={48} tickFormatter={tickNumber} />
    <Tooltip content={({active,payload,label}) => active && payload?.length ? <div className="rounded-lg border bg-popover p-2 text-popover-foreground shadow-md"><p>{plot.x_label}: {Number(label).toPrecision(6)}</p>{payload.map(p => <p key={String(p.dataKey)} style={{color:p.color}}>{p.name}: {Number(p.value).toPrecision(6)} ± {Number(p.payload[String(p.dataKey).replace('run','error')]).toPrecision(3)}</p>)}</div> : null} />
    {!oneColour && <Legend verticalAlign="top" height={28} />}
    {runs.map((run,i) => <Line key={run} dataKey={`run${run}`} name={`Run ${run}`} stroke={colors[oneColour ? 0 : i%colors.length]} dot={false} connectNulls isAnimationActive={false}>{errors.has(run) && <ErrorBar dataKey={`error${run}`} direction="y" width={2} />}</Line>)}
  </LineChart>
})

const JsonPreview = memo(function JsonPreview({value}: {value: unknown}) {
  const preview = useMemo(() => {
    let truncated = false
    const text = JSON.stringify(value, (_key, v) => {
      if (Array.isArray(v) && v.length > 200) { truncated = true; return v.slice(0,200) }
      return v
    }, 2)
    return {text: text.slice(0,100_000), truncated: truncated || text.length > 100_000}
  }, [value])
  return <>{preview.truncated && <p className="text-xs text-muted-foreground">Preview shortened. Export includes all data.</p>}<pre className="text-xs overflow-auto max-h-96 rounded border p-3">{preview.text}</pre></>
})
/** The measured values in a node's output: every {value, error?, unit?} with
 *  where it sits ("run 7 · counts"), for a table instead of raw JSON. */
export function measuredValues(values: unknown, path: string[] = [], out: { where: string; value: number; error?: number; unit?: string }[] = []) {
  if (out.length >= 500 || values === null || typeof values !== 'object') return out
  const v = values as Record<string, unknown>
  if (typeof v.value === 'number') {
    out.push({ where: path.join(' · ') || '—', value: v.value,
               error: typeof v.error === 'number' ? v.error : undefined,
               unit: typeof v.unit === 'string' ? v.unit : undefined })
    return out
  }
  for (const [key, child] of Object.entries(v)) {
    const label = Array.isArray(values) ? `${Number(key) + 1}` : /^\d+$/.test(key) ? `run ${key}` : key
    measuredValues(child, [...path, label], out)
  }
  return out
}
const fmt = (n: number) => Math.abs(n) >= 1e6 || (n !== 0 && Math.abs(n) < 1e-3) ? n.toExponential(3) : Number(n.toPrecision(6)).toString()

function NodeSummary({id,values}: {id: string; values: unknown}) {
  const [open,setOpen] = useState(false)
  const rows = useMemo(() => measuredValues(values), [values])
  return <details className="rounded border p-3" onToggle={e => setOpen(e.currentTarget.open)}><summary className="cursor-pointer text-sm font-medium">{id}</summary>{open && <div className="mt-2 overflow-x-auto">{rows.length ? (
    <table className="text-sm tabular-nums"><tbody>{rows.map((r, i) => <tr key={i} className="border-t"><td className="py-1 pr-4 text-muted-foreground">{r.where}</td><td className="py-1 pr-2 text-right">{fmt(r.value)}{r.error !== undefined && <> ± {fmt(r.error)}</>}</td><td className="py-1 text-muted-foreground">{r.unit ?? ''}</td></tr>)}</tbody></table>
  ) : <JsonPreview value={values} />}</div>}</details>
}

/** Scans of several saved reports on one chart: each report's x–y plots
 *  (a yield against beam energy, a target scan) in a colour of its own. */
export function CompareChart({ sets }: { sets: { name: string; plot: Exclude<AnalysisPlot, {kind: 'histogram'}> }[] }) {
  const xLabels = Array.from(new Set(sets.map(s => s.plot.x_label)))
  const yLabels = Array.from(new Set(sets.map(s => s.plot.y_label)))
  const csvText = 'series,run,x,y,error\n' + sets.flatMap(s => s.plot.points.map(p => [JSON.stringify(s.name), p.run, p.x, p.y, p.error].join(','))).join('\n')
  return <article className="space-y-2 rounded-lg border bg-background p-3">
    <div className="flex items-center justify-between gap-2"><h3 className="text-sm font-medium">{yLabels.join(' / ')} against {xLabels.join(' / ')}</h3>
      <Button size="sm" variant="ghost" onClick={() => download('comparison.csv', csvText, 'text/csv')}>CSV</Button></div>
    {(xLabels.length > 1 || yLabels.length > 1) && <p className="text-xs text-warning">Not the same quantities: check the axes before comparing.</p>}
    <div className="h-72 w-full text-xs"><ResponsiveContainer width="100%" height="100%">
      <ScatterChart margin={{ top: 28, right: 16, bottom: 20, left: 0 }}>
        <CartesianGrid strokeDasharray="3 3" stroke={grid} />
        <XAxis {...axis} dataKey="x" type="number" domain={['auto', 'auto']} label={{ value: xLabels[0], position: 'bottom', offset: 0 }} tickFormatter={tickNumber} />
        <YAxis {...axis} dataKey="y" type="number" width={48} tickFormatter={tickNumber} />
        <Tooltip content={({ active, payload }) => { const p = payload?.[0]?.payload; return active && p ? <div className="rounded border bg-popover p-2 text-popover-foreground">{p.series}<br />Run {p.run}<br />x: {Number(p.x).toPrecision(6)}<br />y: {Number(p.y).toPrecision(6)} ± {Number(p.error).toPrecision(3)}</div> : null }} />
        <Legend verticalAlign="top" height={28} />
        {sets.map((s, i) => <Scatter key={s.name} name={s.name} data={s.plot.points.map(p => ({ ...p, series: s.name }))} fill={colors[i % colors.length]} line={{ stroke: colors[i % colors.length], strokeOpacity: 0.4 }} isAnimationActive={false}>
          <ErrorBar dataKey="error" direction="y" width={4} stroke={colors[i % colors.length]} />
        </Scatter>)}
      </ScatterChart>
    </ResponsiveContainer></div>
  </article>
}
