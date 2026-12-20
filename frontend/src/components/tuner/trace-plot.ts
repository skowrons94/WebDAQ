/**
 * One way to draw a digitizer trace (Waveforms page and Tuner): time in ns,
 * the y axis named by what the trace is, and the digital probes as filled,
 * labelled lanes under it (a 0/1 step at the bottom of the trace was not seen).
 */
import { plotHex, seriesOption } from '@/lib/jsroot-style'
import { traceSamples } from '@/lib/trace-metrics'
import { gatePolygon, traceLanes } from '@/components/tuner/probes'

/** Probe 1 green, probe 2 red, on both pages. */
export const PROBE_COLOURS = ['16a34a', 'dc2626']

/* eslint-disable @typescript-eslint/no-explicit-any */
export interface TraceToDraw {
  /** The canvas name (JSROOT keeps one per element). */
  name: string
  /** The trace as JSROOT.parse gives it. */
  trace: any
  /** Time per point (doubled in dual trace). */
  sampleNs: number
  /** The model's sample time is known: the axis is in ns, else in samples. */
  timeKnown: boolean
  yTitle: string
  /** Digital probes as parsed, with their names; null where there is none. */
  probes: { data: any; label: string }[]
}

/** Draws the trace; returns its samples and those of each probe drawn. */
export async function drawTrace(el: HTMLElement, o: TraceToDraw): Promise<{ samples: Float64Array | null; probes: (Float64Array | null)[] }> {
  const J = (window as any).JSROOT
  const h = o.trace
  h.fStats = 0
  const samples = h.fName === 'no_data' ? null : traceSamples(h)
  const n = samples?.length ?? 0
  const canvas = J.create('TCanvas')
  canvas.fName = o.name
  // The series colour, given pre-inverted for JSROOT's dark mode (lib/jsroot-style.ts).
  canvas.fPrimitives.Add(h, seriesOption('hist', false))
  const probes = o.probes.map((p) => {
    if (!samples || !p.data || p.data.fName === 'no_data') return null
    const s = traceSamples(p.data)
    return s && s.length === n ? s : null
  })
  if (samples && n) {
    const xMax = o.timeKnown ? n * o.sampleNs : n
    h.fXaxis.fXmin = 0
    h.fXaxis.fXmax = xMax
    h.fXaxis.fTitle = o.timeKnown ? 'Time (ns)' : 'Time (samples)'
    h.fYaxis.fTitle = o.yTitle
    const drawn = o.probes.map((p, k) => ({ ...p, s: probes[k], colour: PROBE_COLOURS[k] ?? '6b7280' })).filter((p) => p.s)
    if (drawn.length) {
      let lo = Infinity, hi = -Infinity
      for (let i = 0; i < n; i++) { const v = samples[i]; if (v < lo) lo = v; if (v > hi) hi = v }
      const lanes = traceLanes(lo, hi, drawn.length)
      h.fMinimum = lanes.min
      h.fMaximum = lanes.max
      const scale = xMax / n
      // At least ~4 px on a 1000 px plot.
      const minWidth = Math.max(1, Math.ceil(n / 250))
      drawn.forEach((p, k) => {
        const lane = lanes.lanes[k]
        const c = plotHex(p.colour)
        const poly = gatePolygon(p.s!, lane.base, lane.top, minWidth)
        const g = poly
          ? J.createTGraph(poly.x.length, poly.x.map((x) => x * scale), poly.y)
          : J.createTGraph(2, [0, xMax], [lane.base, lane.base])
        g.fName = `${o.name}_probe${k}`
        g.fTitle = ''
        canvas.fPrimitives.Add(g, poly ? `F fill_${c}cc line_${c}` : `L line_${c}`)
        const t = J.create('TLatex')
        t.fTitle = p.label
        t.fX = xMax * 0.005
        // Inside the lane, at the start of the record (before the trigger).
        t.fY = (lane.base + lane.top) / 2
        t.fTextFont = 43
        t.fTextSize = 11
        t.fTextAlign = 12
        t.fTextColor = 1
        canvas.fPrimitives.Add(t, '')
      })
    }
  }
  await J.redraw(el, canvas)
  return { samples, probes }
}
