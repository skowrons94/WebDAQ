'use client'

import { useEffect, useRef, useState } from 'react'
import { Trash2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { NumericInput } from '@/components/ui/numeric-input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { useToast } from '@/components/ui/use-toast'
import { putSlowScheme, type SlowDevice, type SlowScheme, type SchemeItemType, type SlowSchemeItem } from '@/lib/api'
import { serverMessage } from '@/lib/logbook'
import { itemReach, movedItem, newSchemeItem, schemeProblem, schemeState, snapPoint } from '@/lib/slow-control'
import { cn } from '@/lib/utils'
import { Box, Label as SchemeText, Live, Pipe } from './scheme-view'

const ADD: { type: SchemeItemType; label: string }[] = [
  { type: 'valve', label: 'Valve' }, { type: 'pump', label: 'Pump' }, { type: 'relay', label: 'Relay' },
  { type: 'gauge', label: 'Gauge' }, { type: 'value', label: 'Value' }, { type: 'pipe', label: 'Pipe' },
  { type: 'box', label: 'Box' }, { type: 'text', label: 'Text' },
]
const LIVE: SchemeItemType[] = ['valve', 'pump', 'relay', 'gauge', 'value']

type Drag =
  | { kind: 'item'; i: number; from: [number, number]; start: SlowSchemeItem }
  | { kind: 'point'; i: number; p: number }

/**
 * The scheme edited on the drawing: items dragged on a 10-unit grid, pipes
 * drawn point by point, each item's device, reading and name beside it.
 * Nothing changes on the server until Save (checked there as a setup file's).
 */
export function SchemeEditor({ scheme, devices, onCancel, onSaved }: {
  scheme: SlowScheme | null
  devices: SlowDevice[]
  onCancel: () => void
  onSaved: (scheme: SlowScheme | null) => void
}) {
  const { toast } = useToast()
  const [draft, setDraft] = useState<SlowScheme>(() => structuredClone(scheme ?? { size: [1200, 700], items: [] }))
  const [selected, setSelected] = useState<number | null>(null)
  // A pipe being drawn: its points so far (a click adds one).
  const [drawing, setDrawing] = useState<[number, number][] | null>(null)
  const [saving, setSaving] = useState(false)
  const svg = useRef<SVGSVGElement>(null)
  const drag = useRef<Drag | null>(null)
  const [w, h] = draft.size
  const chosen = selected !== null ? draft.items[selected] : null

  const at = (e: { clientX: number; clientY: number }): [number, number] => {
    const m = svg.current?.getScreenCTM()
    if (!m) return [0, 0]
    const p = new DOMPoint(e.clientX, e.clientY).matrixTransform(m.inverse())
    return [p.x, p.y]
  }
  const setItem = (i: number, item: SlowSchemeItem) =>
    setDraft((d) => ({ ...d, items: d.items.map((x, j) => (j === i ? item : x)) }))
  const remove = (i: number) => {
    setDraft((d) => ({ ...d, items: d.items.filter((_, j) => j !== i) }))
    setSelected(null)
  }
  const add = (type: SchemeItemType) => {
    if (type === 'pipe') { if (!drawing) { setDrawing([]); setSelected(null) } return }
    // New items on a grid of free-ish places: they do not hide each other.
    const n = draft.items.length
    const place: [number, number] = [w / 2 - 240 + (n % 4) * 160, h / 2 - 140 + (Math.floor(n / 4) % 3) * 140]
    const item = newSchemeItem(type, snapPoint(place, draft.size), devices)
    setDraft((d) => ({ ...d, items: [...d.items, movedItem(item, 0, 0, d.size)] }))
    setSelected(draft.items.length)
  }
  const finishPipe = () => {
    if (drawing && drawing.length >= 2) {
      setDraft((d) => ({ ...d, items: [...d.items, { type: 'pipe', points: drawing }] }))
      setSelected(draft.items.length)
    }
    setDrawing(null)
  }

  // Delete removes the chosen item; Escape ends a pipe or the choice.
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.closest('input, textarea, [role=combobox], [role=listbox]')) return
      if (e.key === 'Escape') { if (drawing) setDrawing(null); else setSelected(null) }
      if ((e.key === 'Delete' || e.key === 'Backspace') && selected !== null) { e.preventDefault(); remove(selected) }
      if (e.key === 'Enter' && drawing) finishPipe()
    }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  })

  const down = (e: React.PointerEvent, d: Drag) => {
    if (drawing) return
    e.stopPropagation()
    try { svg.current?.setPointerCapture(e.pointerId) } catch { /* a pointer that is gone: dragged without capture */ }
    drag.current = d
    setSelected(d.i)
  }
  const move = (e: React.PointerEvent) => {
    const d = drag.current
    if (!d) return
    const [x, y] = at(e)
    if (d.kind === 'item') {
      setItem(d.i, movedItem(d.start, x - d.from[0], y - d.from[1], draft.size))
    } else {
      const pipe = draft.items[d.i]
      const points = (pipe.points ?? []).map((p, k) => (k === d.p ? snapPoint([x, y], draft.size) : p))
      setItem(d.i, { ...pipe, points })
    }
  }
  const up = () => { drag.current = null }

  const save = async () => {
    const problem = schemeProblem(draft, devices)
    if (problem) {
      if (problem.index >= 0) setSelected(problem.index)
      toast({ title: 'Not saved', description: problem.message, variant: 'destructive' })
      return
    }
    setSaving(true)
    try {
      onSaved(await putSlowScheme(draft))
      toast({ title: 'Scheme saved' })
    } catch (error) {
      toast({ title: 'Not saved', description: serverMessage(error, 'The server did not answer.'), variant: 'destructive' })
    } finally {
      setSaving(false)
    }
  }
  const removeScheme = async () => {
    try {
      onSaved(await putSlowScheme(null))
      toast({ title: 'Scheme removed' })
    } catch (error) {
      toast({ title: 'Not removed', description: serverMessage(error, 'The server did not answer.'), variant: 'destructive' })
    }
  }

  return (
    <div className="grid gap-3 xl:grid-cols-[minmax(0,1fr)_18rem]">
      <div className="grid min-w-0 gap-2">
        <div className="flex flex-wrap items-center gap-1.5">
          {ADD.map((a) => (
            <Button key={a.type} size="sm" variant={a.type === 'pipe' && drawing ? 'default' : 'outline'} className="h-8"
                    onClick={() => add(a.type)}>{a.label}</Button>
          ))}
          {drawing && (
            <span className="text-xs text-muted-foreground">
              Click the points, then <Button size="sm" variant="link" className="h-auto p-0 text-xs" onClick={finishPipe}>finish</Button> (Enter).
            </span>
          )}
          <div className="ml-auto flex gap-2">
            <Button size="sm" variant="outline" className="h-8" onClick={onCancel}>Cancel</Button>
            <Button size="sm" className="h-8" disabled={saving} onClick={() => void save()}>{saving ? 'Saving…' : 'Save'}</Button>
          </div>
        </div>
        <Card className="min-w-0 overflow-hidden">
          <CardContent className="overflow-x-auto p-2">
            <svg ref={svg} viewBox={`0 0 ${w} ${h}`} className={cn('h-auto w-full touch-none select-none', drawing && 'cursor-crosshair')}
                 style={{ minWidth: Math.min(w, 700) }} role="application" aria-label="Scheme editor"
                 onPointerMove={move} onPointerUp={up} onPointerLeave={up}
                 onPointerDown={(e) => {
                   if (drawing) setDrawing([...drawing, snapPoint(at(e), draft.size)])
                   else setSelected(null)
                 }}>
              <defs>
                <pattern id="sc-grid" width={GRID_DRAWN} height={GRID_DRAWN} patternUnits="userSpaceOnUse">
                  <circle cx={0} cy={0} r={1.2} className="fill-muted-foreground/25" />
                </pattern>
              </defs>
              <rect x={0} y={0} width={w} height={h} fill="url(#sc-grid)" />
              {draft.background && (
                <image href={draft.background} x={0} y={0} width={w} height={h} preserveAspectRatio="xMidYMid meet" opacity={0.6} />
              )}
              {draft.items.map((item, i) => item.type === 'pipe' ? (
                <g key={i} className="cursor-move" onPointerDown={(e) => down(e, { kind: 'item', i, from: at(e), start: item })}>
                  {/* A wider, invisible line: a thin pipe is easy to grab. */}
                  <polyline points={(item.points ?? []).map((p) => p.join(',')).join(' ')} fill="none" stroke="transparent" strokeWidth={18} />
                  <Pipe item={item} />
                </g>
              ) : null)}
              {draft.items.map((item, i) => item.type === 'box' ? (
                <g key={i} className="cursor-move" onPointerDown={(e) => down(e, { kind: 'item', i, from: at(e), start: item })}>
                  <Box item={item} />
                  {selected === i && <Outline item={item} />}
                </g>
              ) : null)}
              {draft.items.map((item, i) => {
                if (item.type === 'pipe' || item.type === 'box') return null
                const state = LIVE.includes(item.type) ? schemeState(item, devices) : null
                return (
                  <g key={i} className="cursor-move" onPointerDown={(e) => down(e, { kind: 'item', i, from: at(e), start: item })}>
                    {item.type === 'text' ? <><HitArea item={item} /><SchemeText item={item} /></> : (
                      <Live item={item} tone={state!.tone} text={state!.text} chosen={false}
                            label={item.label || state!.reading?.label || item.reading || ''} />
                    )}
                    {selected === i && <Outline item={item} />}
                  </g>
                )
              })}
              {chosen?.type === 'pipe' && (chosen.points ?? []).map((p, k) => (
                <circle key={k} cx={p[0]} cy={p[1]} r={8} className="cursor-grab fill-background stroke-primary" strokeWidth={2.5}
                        onPointerDown={(e) => down(e, { kind: 'point', i: selected!, p: k })} />
              ))}
              {drawing && drawing.length > 0 && (
                <polyline points={drawing.map((p) => p.join(',')).join(' ')} fill="none" className="stroke-primary"
                          strokeWidth={6} strokeDasharray="8 6" strokeLinecap="round" />
              )}
            </svg>
          </CardContent>
        </Card>
      </div>

      <Card className="h-fit">
        <CardContent className="grid gap-3 p-4">
          {chosen ? (
            <ItemForm item={chosen} devices={devices} onChange={(item) => setItem(selected!, item)} onRemove={() => remove(selected!)} />
          ) : (
            <>
              <p className="text-sm text-muted-foreground">Drag an item to move it; click one to change it.</p>
              <div className="grid grid-cols-2 gap-2">
                <div className="grid gap-1.5">
                  <Label htmlFor="sc-w">Width</Label>
                  <NumericInput id="sc-w" min={100} max={5000} step={10} value={w}
                                onValueChange={(v) => setDraft((d) => ({ ...d, size: [v, d.size[1]] }))} />
                </div>
                <div className="grid gap-1.5">
                  <Label htmlFor="sc-h">Height</Label>
                  <NumericInput id="sc-h" min={100} max={5000} step={10} value={h}
                                onValueChange={(v) => setDraft((d) => ({ ...d, size: [d.size[0], v] }))} />
                </div>
              </div>
              {scheme && (
                <ConfirmAction
                  trigger={<Button variant="destructiveOutline" size="sm" className="justify-self-start">Remove scheme</Button>}
                  title="Remove the scheme?" description="The page shows the devices only. Download the setup first to keep it."
                  confirmLabel="Remove" onConfirm={removeScheme}
                />
              )}
            </>
          )}
        </CardContent>
      </Card>
    </div>
  )
}

/** Something to click for an item that draws little (an emptied text). */
function HitArea({ item }: { item: SlowSchemeItem }) {
  const [x, y] = item.at ?? [0, 0]
  const r = itemReach(item)
  return <rect x={x - r.left - 4} y={y - r.up - 4} width={r.left + r.right + 8} height={r.up + r.down + 8} fill="transparent" />
}

// The grid as drawn: every 20 units (the snap is 10).
const GRID_DRAWN = 20

/** A dashed frame around the chosen item. */
function Outline({ item }: { item: SlowSchemeItem }) {
  const [x, y] = item.at ?? [0, 0]
  const [bw, bh] = item.type === 'box' && Array.isArray(item.size) ? item.size
    : item.type === 'gauge' || item.type === 'value' ? [150, 58] : item.type === 'text' ? [0, 0] : [72, 72]
  const box = item.type === 'box' ? [x - 6, y - 6, bw + 12, bh + 12]
    : item.type === 'text' ? [x - 6, y - 22, Math.max(60, (item.text?.length ?? 4) * 9), 30]
    : [x - bw / 2, y - bh / 2, bw, bh]
  return <rect x={box[0]} y={box[1]} width={box[2]} height={box[3]} rx={6} fill="none" className="stroke-primary"
               strokeWidth={2} strokeDasharray="6 4" pointerEvents="none" />
}

/** The chosen item's settings. */
function ItemForm({ item, devices, onChange, onRemove }: {
  item: SlowSchemeItem
  devices: SlowDevice[]
  onChange: (item: SlowSchemeItem) => void
  onRemove: () => void
}) {
  const live = LIVE.includes(item.type)
  const device = devices.find((d) => d.label === item.device)
  return (
    <>
      <p className="text-sm font-medium capitalize">{item.type}</p>
      {item.type === 'text' ? (
        <div className="grid gap-1.5">
          <Label htmlFor="sc-text">Text</Label>
          <Input id="sc-text" value={item.text ?? ''} maxLength={120} onChange={(e) => onChange({ ...item, text: e.target.value })} />
        </div>
      ) : item.type !== 'pipe' && (
        <div className="grid gap-1.5">
          <Label htmlFor="sc-item-label">Name</Label>
          <Input id="sc-item-label" value={item.label ?? ''} maxLength={60}
                 placeholder={live ? (device?.readings.find((r) => r.id === item.reading)?.label ?? '') : ''}
                 onChange={(e) => onChange({ ...item, label: e.target.value })} />
        </div>
      )}
      {live && (
        <>
          <div className="grid gap-1.5">
            <Label>Device</Label>
            <Select value={item.device || undefined}
                    onValueChange={(v) => onChange({ ...item, device: v,
                      reading: newSchemeItem(item.type, [0, 0], devices.filter((d) => d.label === v)).reading ?? '' })}>
              <SelectTrigger aria-label="Device"><SelectValue placeholder="Device" /></SelectTrigger>
              <SelectContent>{devices.map((d) => <SelectItem key={d.id} value={d.label}>{d.label}</SelectItem>)}</SelectContent>
            </Select>
          </div>
          <div className="grid gap-1.5">
            <Label>Reading</Label>
            <Select value={item.reading || undefined} onValueChange={(v) => onChange({ ...item, reading: v })}>
              <SelectTrigger aria-label="Reading"><SelectValue placeholder="Reading" /></SelectTrigger>
              <SelectContent>{(device?.readings ?? []).map((r) => <SelectItem key={r.id} value={r.id}>{r.label}</SelectItem>)}</SelectContent>
            </Select>
          </div>
        </>
      )}
      {(item.type === 'valve' || item.type === 'pump' || item.type === 'relay') && (
        <div className="grid gap-1.5">
          <Label>Turned</Label>
          <Select value={String(item.rotate ?? 0)} onValueChange={(v) => onChange({ ...item, rotate: Number(v) as 0 | 90 | 180 | 270 })}>
            <SelectTrigger aria-label="Turned"><SelectValue /></SelectTrigger>
            <SelectContent>{[0, 90, 180, 270].map((r) => <SelectItem key={r} value={String(r)}>{r}°</SelectItem>)}</SelectContent>
          </Select>
        </div>
      )}
      {item.type === 'text' && (
        <div className="grid gap-1.5">
          <Label htmlFor="sc-size">Size</Label>
          <NumericInput id="sc-size" min={6} max={72} step={1} value={typeof item.size === 'number' ? item.size : 15}
                        onValueChange={(v) => onChange({ ...item, size: v })} />
        </div>
      )}
      {item.type === 'box' && Array.isArray(item.size) && (
        <div className="grid grid-cols-2 gap-2">
          <div className="grid gap-1.5">
            <Label htmlFor="sc-bw">Width</Label>
            <NumericInput id="sc-bw" min={10} max={5000} step={10} value={item.size[0]}
                          onValueChange={(v) => onChange({ ...item, size: [v, (item.size as [number, number])[1]] })} />
          </div>
          <div className="grid gap-1.5">
            <Label htmlFor="sc-bh">Height</Label>
            <NumericInput id="sc-bh" min={10} max={5000} step={10} value={item.size[1]}
                          onValueChange={(v) => onChange({ ...item, size: [(item.size as [number, number])[0], v] })} />
          </div>
        </div>
      )}
      {item.type === 'pipe' && (
        <>
          <div className="grid gap-1.5">
            <Label htmlFor="sc-pw">Width</Label>
            <NumericInput id="sc-pw" min={1} max={40} step={1} value={item.width ?? 6} onValueChange={(v) => onChange({ ...item, width: v })} />
          </div>
          <p className="text-xs text-muted-foreground">Drag a round handle to move a point.</p>
        </>
      )}
      <Button variant="destructiveOutline" size="sm" className="justify-self-start" onClick={onRemove}>
        <Trash2 className="mr-1.5 h-3.5 w-3.5" />Remove
      </Button>
    </>
  )
}
