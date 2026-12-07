'use client'

/**
 * Online coincidences: the operator writes each gate as a sentence —
 *
 *   Spectrum of [channels] [in coincidence with | with a veto from] [partners]
 *   within ± [window] ns (at least [n] of them)
 *
 * — and watches, live, what it lets through: the gated spectrum of each
 * channel, the Δt spectrum to the partners (to choose the window, and to align
 * the channels in time with one click), and optionally the energy-energy matrix
 * and the sum spectrum (the calibrated energy of a hit and its partners, added).
 *
 * Only channels on one clock can be compared: the channel picker greys out the
 * boards that do not share a clock with what is already picked, and says why.
 */

import { hasHitStream } from '@/lib/daq-drivers'
import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  alignCoincGate, getBoardsWithDrivers, getCoincConfig, getCoincDt, getCoincMatrix,
  getCoincSpectrum, getCoincStatus, getCoincSum, getIntervalHistogram, getSaveData, putCoincConfig, resetCoincidences,
  type CoincChannel, type CoincConfig, type CoincEnergyWindow, type CoincGate, type CoincStatus,
} from '@/lib/api'
import { RootPlot } from '@/components/root-plot'
import { boardLabel as sharedBoardLabel } from '@/lib/board-label'
import { formatHz } from '@/lib/format-rate'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { NumericInput } from '@/components/ui/numeric-input'
import { Switch } from '@/components/ui/switch'
import { Badge } from '@/components/ui/badge'
import { Checkbox } from '@/components/ui/checkbox'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { useAccount } from '@/hooks/use-account'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import { EmptyState } from '@/components/ui/empty-state'
import { ConfirmAction } from '@/components/ui/confirm-action'
import { useToast } from '@/components/ui/use-toast'
import { useDashboardTabStore } from '@/store/dashboard-tab-store'
import { AlertTriangle, ChevronDown, Crosshair, FileOutput, GitMerge, Plus, RotateCcw, Save, Trash2, Undo2, X } from 'lucide-react'
import { formatTime } from '@/lib/datetime'
import Link from 'next/link'
import { SAVE_MODE_LABELS, saveMode } from '@/lib/save-mode'

type Board = { id: string; name: string; chan: number; dpp?: string; vendor?: string }

const REFRESH_MS = 2500

const key = (c: CoincChannel) => `${c.board}:${c.channel}`

type Start = 'gated' | 'veto' | 'sum' | 'pairs'

// The four ways to start a gate, each a filled-in gate the operator then
// completes by picking channels.
const STARTS: { kind: Start; title: string; line: string }[] = [
  { kind: 'gated', title: 'Gated spectrum', line: 'The spectrum of some channels when others fire' },
  { kind: 'veto', title: 'Veto', line: 'The spectrum of some channels when others do not fire' },
  { kind: 'sum', title: 'Sum of detectors', line: 'Hits close in time, their energies added' },
  { kind: 'pairs', title: 'Front/back pairs', line: 'Two sides firing with matching energies, as on a Si strip detector' },
]

function newGate(index: number, kind: Start = 'gated'): CoincGate {
  const base: CoincGate = {
    id: Math.random().toString(16).slice(2, 10),
    name: STARTS.find((s) => s.kind === kind)?.title ?? `Gate ${index}`,
    enabled: true,
    channels: [],
    partners: [],
    mode: 'coincidence',
    window_ns: 100,
    min_partners: 1,
    dt_range_ns: 1000,
    matrix: false,
    sum: false,
    sum_partners: 'all',
    sum_max_kev: 16384,
    sum_bin_kev: 1,
    channel_energy: null,
    partner_energy: null,
    sum_energy: null,
    match_kev: null,
    write: false,
  }
  if (kind === 'veto') return { ...base, mode: 'anticoincidence' }
  if (kind === 'sum') return { ...base, min_partners: 0, sum: true }
  if (kind === 'pairs') return { ...base, match_kev: 50, matrix: true, window_ns: 50 }
  return base
}

/** Every hit of a set of detectors, with whatever partners it has among them. */
function isSumOfDetectors(g: CoincGate): boolean {
  if (g.mode !== 'coincidence' || g.min_partners !== 0) return false
  const a = g.channels.map(key).sort().join(',')
  return a === g.partners.map(key).sort().join(',')
}

// The server refuses a sum spectrum of more bins than this (256 kB per gate).
const MAX_SUM_BINS = 65536

function formatCount(n: number): string {
  if (n >= 1e9) return `${(n / 1e9).toFixed(2)} G`
  if (n >= 1e6) return `${(n / 1e6).toFixed(2)} M`
  if (n >= 1e4) return `${(n / 1e3).toFixed(1)} k`
  return n.toLocaleString()
}

// The site's one rate format (lib/format-rate.ts).
const formatRate = (r: number) => formatHz(r)

// ───────────────────────────────────────────────────────────── channel picking

function boardLabel(b: Board | undefined, id: string) {
  return sharedBoardLabel(b, id)
}

// The words of the axes, the same on every plot of the page. The server sends
// the gated spectrum on 0…N channels, or mapped to keV when the channel is
// calibrated (its axis then no longer starts at 0).
const COUNTS = 'Counts / bin'
const energyTitle = (h: any) => (h?.fXaxis && Number(h.fXaxis.fXmin) !== 0 ? 'Energy (keV)' : 'ADC channel')

function ChannelChips({ value, boards, onRemove, empty }: {
  value: CoincChannel[]
  boards: Board[]
  onRemove?: (c: CoincChannel) => void
  empty: string
}) {
  if (!value.length) return <span className="text-sm italic text-muted-foreground">{empty}</span>
  return (
    <span className="inline-flex flex-wrap gap-1">
      {value.map((c) => (
        // One chip never breaks between the board's name and its number.
        <Badge key={key(c)} variant="secondary" className={`gap-1 whitespace-nowrap font-normal ${onRemove ? 'py-0 pr-0' : ''}`}>
          {boardLabel(boards.find((b) => b.id === c.board), c.board)} · ch {c.channel}
          {onRemove && (
            // The × is small, its hit area is not: 32 px, enough for a finger.
            <button type="button" aria-label={`Remove channel ${c.channel}`} onClick={() => onRemove(c)}
                    className="-my-1 inline-flex h-8 w-8 items-center justify-center rounded-sm opacity-60 hover:opacity-100">
              <X className="h-3 w-3" />
            </button>
          )}
        </Badge>
      ))}
    </span>
  )
}

/** A grid of every channel of every board; boards on another clock are off. */
function ChannelPicker({ open, onOpenChange, title, boards, value, other, domains, onChange }: {
  open: boolean
  onOpenChange: (o: boolean) => void
  title: string
  boards: Board[]
  value: CoincChannel[]
  other: CoincChannel[]            // the other side of the gate, for the clock check
  domains: Record<string, string>
  onChange: (v: CoincChannel[]) => void
}) {
  const [draft, setDraft] = useState<CoincChannel[]>(value)
  useEffect(() => { if (open) setDraft(value) }, [open, value])
  const picked = new Set(draft.map(key))
  const anchor = [...draft, ...other][0]
  const anchorDomain = anchor ? domains[anchor.board] : undefined

  const toggle = (c: CoincChannel) =>
    setDraft((d) => (picked.has(key(c)) ? d.filter((x) => key(x) !== key(c)) : [...d, c]))

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>
            Only channels on one clock can be in coincidence: one board, or CAEN boards in a synchronised chain.
          </DialogDescription>
        </DialogHeader>
        <div className="max-h-[60vh] space-y-4 overflow-y-auto">
          {boards.map((b) => {
            const foreign = anchorDomain !== undefined && domains[b.id] !== undefined && domains[b.id] !== anchorDomain
            return (
              <div key={b.id} role="group" aria-label={boardLabel(b, b.id)} className={foreign ? 'opacity-50' : ''}>
                <div className="mb-1 flex items-baseline justify-between gap-2">
                  <p className="whitespace-nowrap text-sm font-medium">{boardLabel(b, b.id)}</p>
                  {foreign && <p className="text-xs text-muted-foreground">Different clock</p>}
                </div>
                {/* Four across on a phone: eight buttons of a dialog's width
                    each cut off the last one. */}
                <div className="grid grid-cols-4 gap-1 sm:grid-cols-8">
                  {Array.from({ length: Number(b.chan) || 16 }, (_, ch) => {
                    const c = { board: b.id, channel: ch }
                    const on = picked.has(key(c))
                    return (
                      <Button key={ch} type="button" size="sm" variant={on ? 'default' : 'outline'}
                              className="min-w-0 px-0" disabled={foreign && !on} onClick={() => toggle(c)} aria-pressed={on}>
                        {ch}
                      </Button>
                    )
                  })}
                </div>
              </div>
            )
          })}
        </div>
        <DialogFooter>
          <Button variant="ghost" onClick={() => setDraft([])}>Clear</Button>
          <Button onClick={() => { onChange(draft); onOpenChange(false) }}>Use {draft.length} channel{draft.length === 1 ? '' : 's'}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

// ───────────────────────────────────────────────────────────── one gate

/** A bound that may be left empty (no limit on that side). */
function BoundInput({ value, onChange, label, className }: {
  value: number | null
  onChange: (v: number | null) => void
  label: string
  className?: string
}) {
  const [draft, setDraft] = useState(value == null ? '' : String(value))
  const [focused, setFocused] = useState(false)
  useEffect(() => { if (!focused) setDraft(value == null ? '' : String(value)) }, [value, focused])
  return (
    <Input inputMode="decimal" value={draft} placeholder="any" aria-label={label}
           className={className ?? 'h-7 w-20 pointer-coarse:h-10'}
           onFocus={() => setFocused(true)}
           onBlur={() => { setFocused(false); setDraft(value == null ? '' : String(value)) }}
           onChange={(e) => {
             const text = e.target.value
             setDraft(text)
             if (text.trim() === '') onChange(null)
             else if (Number.isFinite(Number(text))) onChange(Number(text))
           }} />
  )
}

type Condition = 'channel_energy' | 'partner_energy' | 'sum_energy' | 'match_kev'

/** One energy condition as a line: words, the two bounds, the unit, ×. */
function ConditionLine({ gate, which, words, set }: {
  gate: CoincGate
  which: Condition
  words: string
  set: (patch: Partial<CoincGate>) => void
}) {
  const remove = (
    <Button type="button" variant="ghost" size="icon" className="h-7 w-7 pointer-coarse:h-10 pointer-coarse:w-10"
            aria-label={`Remove: ${words}`} onClick={() => set({ [which]: null } as Partial<CoincGate>)}>
      <X className="h-3.5 w-3.5" />
    </Button>
  )
  if (which === 'match_kev') {
    return (
      <div className="flex flex-wrap items-center gap-2">
        <span>{words} ±</span>
        <NumericInput value={gate.match_kev ?? 0} min={0.1} step={5} className="h-7 w-20 pointer-coarse:h-10"
                      onValueChange={(v) => v > 0 && set({ match_kev: v })} aria-label="Energy match in keV" />
        <span>keV of the channel&apos;s</span>
        {remove}
      </div>
    )
  }
  const win = gate[which] ?? { low: null, high: null, unit: 'keV' as const }
  const put = (patch: Partial<CoincEnergyWindow>) => set({ [which]: { ...win, ...patch } } as Partial<CoincGate>)
  return (
    <div className="flex flex-wrap items-center gap-2">
      <span>{words} from</span>
      <BoundInput value={win.low} onChange={(low) => put({ low })} label={`${words}: from`} />
      <span>to</span>
      <BoundInput value={win.high} onChange={(high) => put({ high })} label={`${words}: to`} />
      {which === 'sum_energy' ? <span>keV</span> : (
        <Select value={win.unit} onValueChange={(unit) => put({ unit: unit as CoincEnergyWindow['unit'] })}>
          <SelectTrigger className="h-7 w-auto gap-1 pointer-coarse:h-10" aria-label={`${words}: unit`}><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="keV">keV</SelectItem>
            <SelectItem value="ADC">ADC</SelectItem>
          </SelectContent>
        </Select>
      )}
      {remove}
    </div>
  )
}

function GateEditor({ gate, boards, domains, problems, warnings, onChange, onDelete }: {
  gate: CoincGate
  boards: Board[]
  domains: Record<string, string>
  problems: string[]
  warnings: string[]
  onChange: (g: CoincGate) => void
  onDelete: () => void
}) {
  const [picking, setPicking] = useState<'channels' | 'partners' | 'detectors' | null>(null)
  const sumKind = isSumOfDetectors(gate)
  const set = (patch: Partial<CoincGate>) => {
    const next = { ...gate, ...patch }
    // "At least n of them" cannot ask for more partners than there are. A
    // sum of detectors keeps 0: every hit, with whatever partners it has.
    if (!sumKind) next.min_partners = Math.max(1, Math.min(next.min_partners, next.partners.length || 1))
    onChange(next)
  }
  const veto = gate.mode === 'anticoincidence'
  const sumBins = Math.round(gate.sum_max_kev / gate.sum_bin_kev)

  // The words of each condition, in the gate's own terms.
  const words: Record<Condition, string> = {
    channel_energy: sumKind ? 'Each hit' : 'Channel energy',
    partner_energy: veto ? 'Veto only' : 'Partner energy',
    sum_energy: 'Sum',
    match_kev: 'Partner within',
  }
  const offered: Condition[] = sumKind ? ['channel_energy', 'sum_energy']
    : veto ? ['channel_energy', 'partner_energy']
    : ['channel_energy', 'partner_energy', 'match_kev', 'sum_energy']
  const shown = offered.filter((c) => gate[c] != null)
  const addable = offered.filter((c) => gate[c] == null)
  const addCondition = (c: Condition) =>
    set(c === 'match_kev' ? { match_kev: 50 } : { [c]: { low: null, high: null, unit: 'keV' } } as Partial<CoincGate>)

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <Input value={gate.name} onChange={(e) => set({ name: e.target.value })} className="h-8 max-w-xs font-medium"
               aria-label="Gate name" />
        <div className="ml-auto flex items-center gap-2">
          <Label htmlFor={`en-${gate.id}`} className="text-sm text-muted-foreground">On</Label>
          <Switch id={`en-${gate.id}`} checked={gate.enabled} onCheckedChange={(v) => set({ enabled: v })} />
          <ConfirmAction title="Delete this gate?" description="Its spectra are lost when you save."
                         confirmLabel="Delete" onConfirm={onDelete}
                         trigger={<Button variant="ghost" size="icon" aria-label="Delete gate"><Trash2 className="h-4 w-4" /></Button>} />
        </div>
      </div>

      <div className="space-y-2 rounded-md border bg-muted/30 p-3 text-sm">
        {sumKind ? (
          <div className="flex flex-wrap items-center gap-x-2 gap-y-2 leading-8">
            <span>Sum of</span>
            <ChannelChips value={gate.channels} boards={boards} empty="no detector"
                          onRemove={(c) => {
                            const rest = gate.channels.filter((x) => key(x) !== key(c))
                            set({ channels: rest, partners: rest })
                          }} />
            <Button size="sm" variant="outline" className="h-7" onClick={() => setPicking('detectors')}>
              <Plus className="mr-1 h-3 w-3" />Detectors
            </Button>
            <span>within ±</span>
            <NumericInput value={gate.window_ns} min={1} step={10} className="h-7 w-24"
                          onValueChange={(v) => v > 0 && set({ window_ns: v })} aria-label="Window in ns" />
            <span>ns</span>
          </div>
        ) : (
          <div className="flex flex-wrap items-center gap-x-2 gap-y-2 leading-8">
            <span>Spectrum of</span>
            <ChannelChips value={gate.channels} boards={boards} empty="no channel"
                          onRemove={(c) => set({ channels: gate.channels.filter((x) => key(x) !== key(c)) })} />
            <Button size="sm" variant="outline" className="h-7" onClick={() => setPicking('channels')}>
              <Plus className="mr-1 h-3 w-3" />Channels
            </Button>
            <Select value={gate.mode} onValueChange={(v) => set({
              mode: v as CoincGate['mode'],
              // A veto has no sum and no match: drop them rather than refuse the save.
              ...(v === 'anticoincidence' ? { match_kev: null, sum_energy: null, sum: false, matrix: false } : {}),
            })}>
              <SelectTrigger className="h-7 w-auto gap-1"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="coincidence">in coincidence with</SelectItem>
                <SelectItem value="anticoincidence">with a veto from</SelectItem>
              </SelectContent>
            </Select>
            <ChannelChips value={gate.partners} boards={boards} empty="no partner"
                          onRemove={(c) => set({ partners: gate.partners.filter((x) => key(x) !== key(c)) })} />
            <Button size="sm" variant="outline" className="h-7" onClick={() => setPicking('partners')}>
              <Plus className="mr-1 h-3 w-3" />Partners
            </Button>
            <span>within ±</span>
            <NumericInput value={gate.window_ns} min={1} step={10} className="h-7 w-24"
                          onValueChange={(v) => v > 0 && set({ window_ns: v })} aria-label="Window in ns" />
            <span>ns</span>
            {!veto && (gate.partners.length > 1 || gate.min_partners > 1) && (
              <>
                <span>, at least</span>
                <NumericInput value={gate.min_partners} min={1} max={gate.partners.length} step={1} className="h-7 w-16"
                              onValueChange={(v) => v >= 1 && set({ min_partners: Math.round(v) })} aria-label="Minimum partners" />
                <span>of them</span>
              </>
            )}
          </div>
        )}
        {shown.map((c) => <ConditionLine key={c} gate={gate} which={c} words={words[c]} set={set} />)}
        {addable.length > 0 && (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button size="sm" variant="ghost" className="h-7 px-2 text-muted-foreground pointer-coarse:h-10">
                <Plus className="mr-1 h-3 w-3" />Energy condition
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start">
              {addable.map((c) => (
                <DropdownMenuItem key={c} onSelect={() => addCondition(c)}>{CONDITION_MENU[c](sumKind, veto)}</DropdownMenuItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-x-6 gap-y-2 text-sm">
        {!veto && !sumKind && (
          <label className="flex items-center gap-2">
            <Checkbox checked={gate.matrix} onCheckedChange={(v) => set({ matrix: v === true })} />
            Energy–energy matrix
          </label>
        )}
        {(
          <span className="flex items-center gap-2">
            Δt plot range ±
            <NumericInput value={gate.dt_range_ns} min={1} step={100} className="h-7 w-24"
                          onValueChange={(v) => v > 0 && set({ dt_range_ns: v })} aria-label="Δt range in ns" />
            ns
          </span>
        )}
        {!veto && (
          <label className="flex items-center gap-2">
            <Switch checked={gate.sum} onCheckedChange={(v) => set({ sum: v })} aria-label="Sum spectrum" />
            Sum spectrum
          </label>
        )}
        <label className="flex items-center gap-2">
          <Switch checked={gate.write} onCheckedChange={(v) => set({ write: v })} aria-label="Write to file" />
          Write to file
        </label>
      </div>

      {/* The sum's settings, only once it is on: on a phone each pair of
          label and field wraps as one piece. */}
      {!veto && gate.sum && (
        <div className="space-y-2 rounded-md border p-3 text-sm">
          <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
            {!sumKind && (
              <span className="flex items-center gap-2">
                Partners
                <Select value={gate.sum_partners} onValueChange={(v) => set({ sum_partners: v as CoincGate['sum_partners'] })}>
                  <SelectTrigger className="h-8 w-auto gap-1 pointer-coarse:h-10" aria-label="Partners in the sum"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="all">all in the window</SelectItem>
                    <SelectItem value="nearest">nearest of each channel</SelectItem>
                  </SelectContent>
                </Select>
              </span>
            )}
            <span className="flex items-center gap-2">
              Range 0 –
              <NumericInput value={gate.sum_max_kev} min={1} step={1000} className="h-8 w-24 pointer-coarse:h-10"
                            onValueChange={(v) => v > 0 && set({ sum_max_kev: v })} aria-label="Sum range in keV" />
              keV
            </span>
            <span className="flex items-center gap-2">
              Bin
              <NumericInput value={gate.sum_bin_kev} min={0.01} step={0.5} className="h-8 w-20 pointer-coarse:h-10"
                            onValueChange={(v) => v > 0 && set({ sum_bin_kev: v })} aria-label="Sum bin width in keV" />
              keV
            </span>
          </div>
          <p className={`text-xs ${sumBins > MAX_SUM_BINS ? 'text-warning' : 'text-muted-foreground'}`}>
            {sumBins > MAX_SUM_BINS
              ? `${sumBins.toLocaleString()} bins: at most ${MAX_SUM_BINS.toLocaleString()}. Widen the bins or shorten the range.`
              : `${sumBins.toLocaleString()} bins. Every channel of the gate needs an energy calibration.`}
          </p>
        </div>
      )}

      {problems.length > 0 && (
        <div className="space-y-1 rounded-md border border-warning/40 bg-warning/5 p-2 text-xs text-warning">
          {problems.map((p) => <p key={p} className="flex gap-1"><AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />{p}</p>)}
        </div>
      )}
      {warnings.length > 0 && (
        <div className="space-y-1 rounded-md border border-warning/40 bg-warning/5 p-2 text-xs text-warning">
          {warnings.map((p) => <p key={p} className="flex gap-1"><AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />{p}</p>)}
        </div>
      )}

      <ChannelPicker open={picking === 'channels'} onOpenChange={(o) => !o && setPicking(null)}
                     title="Channels whose spectrum is gated" boards={boards} value={gate.channels}
                     other={gate.partners} domains={domains} onChange={(v) => set({ channels: v })} />
      <ChannelPicker open={picking === 'partners'} onOpenChange={(o) => !o && setPicking(null)}
                     title={veto ? 'Veto channels' : 'Partner channels'} boards={boards} value={gate.partners}
                     other={gate.channels} domains={domains} onChange={(v) => set({ partners: v })} />
      <ChannelPicker open={picking === 'detectors'} onOpenChange={(o) => !o && setPicking(null)}
                     title="Detectors to sum" boards={boards} value={gate.channels}
                     other={[]} domains={domains} onChange={(v) => set({ channels: v, partners: v })} />
    </div>
  )
}

const CONDITION_MENU: Record<Condition, (sumKind: boolean, veto: boolean) => string> = {
  channel_energy: (sumKind) => (sumKind ? 'Energy of each hit' : 'Energy of the channel'),
  partner_energy: (_s, veto) => (veto ? 'Energy of the veto' : 'Energy of a partner'),
  match_kev: () => 'Partner energy close to the channel’s',
  sum_energy: () => 'Sum of the energies',
}

function GateResults({ gate, status, boards, onAligned, canAlign = true }: {
  canAlign?: boolean
  gate: CoincGate
  status: CoincStatus['gates'][number] | undefined
  boards: Board[]
  onAligned: (offsets: Record<string, number>, revisions: { before?: string, after?: string }) => void
}) {
  const { toast } = useToast()
  const [channel, setChannel] = useState<string>(key(gate.channels[0]))
  const [partner, setPartner] = useState<string>('*')
  const [logy, setLogy] = useState(false)
  const [sumLogy, setSumLogy] = useState(false)
  const setTab = useDashboardTabStore((st) => st.setTab)
  // The Δt peak of real coincidences is a few bins wide in a range many times
  // the window: on a phone it was one line at 0. The plot opens on a few
  // windows around 0; "Full range" shows the whole Δt range.
  const [dtFull, setDtFull] = useState(false)
  const dtZoom = 3 * gate.window_ns
  const dtRange: [number, number] | null = !dtFull && dtZoom < gate.dt_range_ns ? [-dtZoom, dtZoom] : null
  useEffect(() => {
    if (!gate.channels.some((c) => key(c) === channel) && gate.channels[0]) setChannel(key(gate.channels[0]))
  }, [gate.channels, channel])
  const [bid, chs] = channel.split(':')
  const sumKind = isSumOfDetectors(gate)
  const veto = gate.mode === 'anticoincidence'
  const label = (k: string) => {
    const [b, c] = k.split(':')
    return `${boardLabel(boards.find((x) => x.id === b), b)} · ch ${c}`
  }

  const align = async () => {
    try {
      const res = await alignCoincGate(gate.id)
      const moved = Object.entries(res.offsets_ns).map(([k, v]) => `${label(k)}: ${v > 0 ? '+' : ''}${v.toFixed(1)} ns`)
      toast({ title: 'Channels aligned in time', description: `${moved.join(', ')}. The gate starts over.` })
      onAligned(res.offsets_ns, { before: res.revision_before, after: res.revision })
    } catch (e: any) {
      toast({ title: 'Could not align', description: e?.response?.data?.message ?? e?.response?.data?.error ?? 'No answer from the server.', variant: 'destructive' })
    }
  }

  return (
    <div className="space-y-3 border-t pt-3">
      <div className="flex flex-wrap items-baseline gap-x-6 gap-y-1 text-sm">
        <span><span className="text-muted-foreground">{veto ? 'Kept (not vetoed)' : sumKind ? 'Hits summed' : 'In coincidence'}: </span>
          <span className="font-semibold tabular-nums">{status ? formatCount(status.passed) : '—'}</span>
          {status?.fraction != null && <span className="text-muted-foreground"> ({(100 * status.fraction).toFixed(1)} % of {formatCount(status.singles)})</span>}
        </span>
        <span><span className="text-muted-foreground">Rate: </span>
          <span className="font-semibold tabular-nums">{status ? formatRate(status.rate) : '—'}</span>
          {status && <span className="text-muted-foreground"> of {formatRate(status.singles_rate)}</span>}
        </span>
        {gate.channels.length > 1 && !sumKind && (
          <Select value={channel} onValueChange={setChannel}>
            <SelectTrigger className="ml-auto h-7 w-auto"><SelectValue /></SelectTrigger>
            <SelectContent>
              {gate.channels.map((c) => <SelectItem key={key(c)} value={key(c)}>{label(key(c))}</SelectItem>)}
            </SelectContent>
          </Select>
        )}
      </div>

      <div className="grid gap-4 xl:grid-cols-2">
        {/* A sum of detectors is read off its sum spectrum: no gated one. */}
        {!sumKind && <div>
          <div className="mb-1 flex items-center justify-between">
            <p className="text-sm font-medium">{veto ? 'Vetoed spectrum' : 'Gated spectrum'} — {label(channel)}</p>
            <label className="flex items-center gap-1 text-xs text-muted-foreground">
              <Checkbox checked={logy} onCheckedChange={(v) => setLogy(v === true)} />Log
            </label>
          </div>
          <RootPlot fetch={() => getCoincSpectrum(gate.id, bid, Number(chs))} deps={[gate.id, channel]} logy={logy}
                    xTitle={energyTitle} yTitle={COUNTS} />
        </div>}
        <div>
          <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
            <div>
              <p className="text-sm font-medium">Δt = t(partner) − t(channel)</p>
              {/* The plot range setting says ±1000 while the axis shows ±300:
                  say that the view is zoomed, and by how much. */}
              <p className="text-xs text-muted-foreground">
                {dtRange
                  ? `Showing ±${dtZoom} ns of ±${gate.dt_range_ns} ns`
                  : `±${gate.dt_range_ns} ns`}
              </p>
            </div>
            <div className="flex items-center gap-2">
              {gate.partners.length > 1 && (
                <Select value={partner} onValueChange={setPartner}>
                  <SelectTrigger className="h-7 w-auto"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="*">All partners</SelectItem>
                    {gate.partners.map((p) => <SelectItem key={key(p)} value={key(p)}>{label(key(p))}</SelectItem>)}
                  </SelectContent>
                </Select>
              )}
              {dtZoom < gate.dt_range_ns && (
                <Button size="sm" variant="outline" className="h-7 pointer-coarse:h-10" aria-pressed={dtFull}
                        onClick={() => setDtFull((v) => !v)}
                        title={dtFull ? `Show ±${dtZoom} ns around 0` : `Show the whole ±${gate.dt_range_ns} ns`}>
                  {dtFull ? 'Around the window' : 'Full range'}
                </Button>
              )}
              {canAlign && <ConfirmAction
                title="Align the partners in time?"
                description={`Shifts each partner's Δt peak against ${label(key(gate.channels[0]))} to 0. The gate's spectra start over.`}
                confirmLabel="Align" onConfirm={align} variant="default"
                trigger={<Button size="sm" variant="outline" className="h-7"><Crosshair className="mr-1 h-3 w-3" />Align in time</Button>} />}
            </div>
          </div>
          <RootPlot fetch={() => getCoincDt(gate.id, bid, Number(chs), partner)} deps={[gate.id, channel, partner]}
                    xTitle="Δt (ns)" yTitle={COUNTS} xRange={dtRange} />
          <p className="mt-1 text-xs text-muted-foreground">
            Set the window to cover the peak. The flat floor is chance.
          </p>
          {(status?.pairs_skipped ?? 0) > 0 && (
            <p className="mt-1 text-xs text-warning">
              {formatCount(status!.pairs_skipped)} pairs not plotted. Narrow the Δt range.
            </p>
          )}
        </div>
        {gate.sum && !veto && (
          <div className="xl:col-span-2">
            <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
              <div className="min-w-0">
                <p className="text-sm font-medium">Sum spectrum</p>
                <p className="text-xs text-muted-foreground">
                  Each hit plus {gate.sum_partners === 'all'
                    ? 'every partner hit in the window' : 'the nearest hit of each partner channel'}, in keV.
                </p>
              </div>
              <label className="flex items-center gap-1 text-xs text-muted-foreground">
                <Checkbox checked={sumLogy} onCheckedChange={(v) => setSumLogy(v === true)} />Log
              </label>
            </div>
            <div className="mb-1 flex flex-wrap gap-x-6 gap-y-1 text-sm">
              <span><span className="text-muted-foreground">Sums: </span>
                <span className="font-semibold tabular-nums">{status?.sum ? formatCount(status.sum.entries) : '—'}</span>
              </span>
              {/* Never lost silently: what falls outside the range is counted. */}
              <span className={(status?.sum?.overflow ?? 0) > 0 ? 'text-warning' : ''}>
                <span className={(status?.sum?.overflow ?? 0) > 0 ? '' : 'text-muted-foreground'}>Above {gate.sum_max_kev} keV: </span>
                <span className="font-semibold tabular-nums">{status?.sum ? formatCount(status.sum.overflow) : '—'}</span>
              </span>
              {(status?.sum?.underflow ?? 0) > 0 && (
                <span className="text-warning">Below 0 keV: <span className="font-semibold tabular-nums">{formatCount(status!.sum!.underflow)}</span></span>
              )}
            </div>
            {status?.sum?.restarted && (
              <p className="mb-1 text-xs text-muted-foreground">
                Started over at {formatTime(status.sum.since * 1000)}. A channel calibration changed.
              </p>
            )}
            {status?.sum && status.sum.missing.length > 0 ? (
              <div className="space-y-2 rounded-md border border-warning/40 bg-warning/5 p-3 text-sm text-warning">
                {/* The gate's problem list above names the channels; this
                    says what to do about it, where the plot would be. */}
                <p className="flex gap-1">
                  <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                  <span>Not filled: {status.sum.missing.length === 1 ? 'one channel has' : `${status.sum.missing.length} channels have`} no energy calibration.</span>
                </p>
                <p className="text-xs text-muted-foreground">
                  Calibrate {status.sum.missing.length === 1 ? 'it' : 'each one'} on the Histograms page. The sum starts once all are calibrated.
                </p>
                <Button size="sm" variant="outline" className="pointer-coarse:h-10" onClick={() => setTab('histograms')}>
                  Open the Histograms page
                </Button>
              </div>
            ) : (
              <RootPlot fetch={() => getCoincSum(gate.id)} deps={[gate.id]} logy={sumLogy}
                        xTitle="Sum energy (keV)" yTitle={COUNTS} />
            )}
          </div>
        )}
        {gate.matrix && !veto && (
          <div className="xl:col-span-2">
            <p className="text-sm font-medium">Energy of {label(key(gate.channels[0]))} (x) against its partner (y)</p>
            {/* The matrix is filled with raw energies; only the 1-D spectra
                are mapped to keV. Said here so nobody reads keV off it. */}
            <p className="mb-1 text-xs text-muted-foreground">
              Both axes in ADC channels, uncalibrated.
            </p>
            <RootPlot fetch={() => getCoincMatrix(gate.id)} deps={[gate.id]} twoD height={360}
                      xTitle={`${label(key(gate.channels[0]))} (ADC channel, uncalibrated)`} yTitle="Partner (ADC channel, uncalibrated)" />
          </div>
        )}
      </div>
    </div>
  )
}

// ───────────────────────────────────────────────────────────── page

export default function CoincidencesDashboard() {
  const { toast } = useToast()
  const [boards, setBoards] = useState<Board[]>([])
  const [saved, setSaved] = useState<CoincConfig | null>(null)
  const [draft, setDraft] = useState<CoincConfig | null>(null)
  const [status, setStatus] = useState<CoincStatus | null>(null)
  const [saving, setSaving] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [intervalChannel, setIntervalChannel] = useState<string>('')
  const [generation, setGeneration] = useState(0)    // bumps when gates start over
  const [savingOn, setSavingOn] = useState<boolean | null>(null)
  // A viewer sees the gates and their spectra; changing them is an operator's.
  const readOnly = useAccount().role === 'viewer'

  const load = useCallback(async () => {
    try {
      const [b, cfg, save] = await Promise.all([getBoardsWithDrivers(), getCoincConfig(), getSaveData()])
      setSavingOn(Boolean(save))
      // Coincidences are built from the hit stream of CAEN and SIS3316 boards:
      // a board of an added driver has none, so it is not offered.
      setBoards((b.data ?? []).filter((x) => hasHitStream(x)).map((x: any) => ({ ...x, id: String(x.id) })))
      setSaved(cfg)
      setDraft(cfg)
      setLoadError(null)
    } catch (e: any) {
      setLoadError(e?.message ?? 'Could not load the coincidence settings')
    }
  }, [])
  useEffect(() => { load() }, [load])

  useEffect(() => {
    let alive = true
    const poll = async () => {
      try { const s = await getCoincStatus(); if (alive) setStatus(s) } catch { /* keep the last */ }
    }
    poll()
    const t = setInterval(poll, REFRESH_MS)
    return () => { alive = false; clearInterval(t) }
  }, [])

  useEffect(() => {
    if (!intervalChannel && boards[0]) setIntervalChannel(`${boards[0].id}:0`)
  }, [boards, intervalChannel])

  // The revision is the server's tag, not an edit.
  const dirty = useMemo(() => JSON.stringify({ ...saved, revision: null }) !== JSON.stringify({ ...draft, revision: null }),
                        [saved, draft])
  const domains = status?.clock_domains ?? {}

  const save = async () => {
    if (!draft) return
    setSaving(true)
    try {
      // What runs save is the run panel's: keep its latest choice.
      const latest = await getCoincConfig()
      const cfg = await putCoincConfig({ ...draft, raw_data: latest.raw_data, coincidence_file: latest.coincidence_file },
                                       saved?.revision)
      setSaved(cfg)
      setDraft(cfg)
      setGeneration((g) => g + 1)
      toast({ title: 'Coincidences saved', description: status?.running ? 'The gates start over.' : 'Applies from the next run.' })
    } catch (e: any) {
      if (e?.response?.status === 409 && e.response.data?.code === 'stale') {
        // Someone else saved first: show theirs; this page's edits are dropped.
        const theirs = e.response.data.config as CoincConfig
        setSaved(theirs)
        setDraft(theirs)
        setGeneration((g) => g + 1)
        toast({ title: 'Not saved', description: 'Changed by someone else. Reloaded.', variant: 'destructive' })
        return
      }
      toast({ title: 'Not saved', description: e?.response?.data?.message ?? e?.response?.data?.error ?? 'No answer from the server.', variant: 'destructive' })
    } finally {
      setSaving(false)
    }
  }

  const reset = async () => {
    await resetCoincidences()
    setGeneration((g) => g + 1)
  }

  if (loadError) {
    return <EmptyState icon={AlertTriangle} title="Could not load the coincidences" action={<Button onClick={load}>Try again</Button>}>{loadError}</EmptyState>
  }
  if (!draft) return <p className="p-6 text-sm text-muted-foreground">Loading…</p>

  const gateStatus = (id: string) => status?.gates.find((g) => g.id === id)
  const live = Boolean(status?.running)
  const late = status?.domains.reduce((n, d) => n + d.late, 0) ?? 0
  const memory = status?.domains.reduce((n, d) => n + d.memory_mb, 0) ?? 0
  const setGate = (i: number, g: CoincGate) => setDraft({ ...draft, gates: draft.gates.map((x, j) => (j === i ? g : x)) })
  const offsets = Object.entries(draft.offsets_ns)
  const addGate = (kind: Start) =>
    setDraft({ ...draft, gates: [...draft.gates, newGate(draft.gates.length + 1, kind)] })
  // What saved runs keep is chosen next to Start run (lib/save-mode.ts);
  // here it is said, from the settings as saved.
  const mode = saveMode(Boolean(savingOn), saved)
  const losses = status?.losses
  const lost = status?.file?.writing && !status.file.raw_data && losses
    ? losses.late + losses.dropped + losses.stalled + losses.untimed : 0
  const [ivBoard, ivChannel] = intervalChannel.split(':')

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-start justify-between gap-3">
            {/* The page heading already says "Coincidences". */}
            <CardTitle className="flex items-center gap-2"><GitMerge className="h-5 w-5" />Gates</CardTitle>
            <div className="flex flex-wrap items-center gap-2">
              {/* Collecting is the normal state during a run: green, not the rose of
                  an action or anything that reads as an error. */}
              <Badge variant="outline" className={live ? 'border-success text-success' : ''}>{live ? 'Collecting' : 'Idle'}</Badge>
              {live && memory >= 0.1 && <Badge variant="outline" title="Hits waiting to be compared">{memory.toFixed(1)} MB pending</Badge>}
              {lost > 0 ? (
                // Without the raw data these hits are gone: said as such.
                <Badge variant="outline" className="border-destructive text-destructive"
                       title="No raw data this run: these hits are in no file">{formatCount(lost)} hits lost</Badge>
              ) : (
                <>
                  {late > 0 && <Badge variant="outline" className="border-warning text-warning"
                                      title="Raise the wait for slower channels">{formatCount(late)} late</Badge>}
                  {(status?.dropped ?? 0) > 0 && <Badge variant="outline" className="border-warning text-warning"
                                                        title="Missing from the gates, kept in the raw data">{formatCount(status!.dropped)} hits not seen</Badge>}
                  {(status?.skipped_blocks ?? 0) > 0 && <Badge variant="outline" className="border-warning text-warning"
                                                               title="Missing from the gates, kept in the raw data">{formatCount(status!.skipped_blocks)} blocks not decoded</Badge>}
                </>
              )}
            </div>
          </div>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="flex flex-wrap items-center gap-2">
            {/* With no gate the empty state below offers the four kinds. */}
            {!readOnly && draft.gates.length > 0 && (
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button disabled={draft.gates.length >= 16}><Plus className="mr-1 h-4 w-4" />New gate</Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="start" className="max-w-xs">
                  {STARTS.map((st) => (
                    <DropdownMenuItem key={st.kind} onSelect={() => addGate(st.kind)} className="flex-col items-start gap-0">
                      <span>{st.title}</span>
                      <span className="text-xs text-muted-foreground">{st.line}</span>
                    </DropdownMenuItem>
                  ))}
                </DropdownMenuContent>
              </DropdownMenu>
            )}
            {/* Two different things: emptying the live spectra (settings
                kept) and storing the gate settings (spectra start over). */}
            {!readOnly && <Button variant="outline" onClick={reset} disabled={!live}
                    title="Gate settings are kept">
              <RotateCcw className="mr-1 h-4 w-4" />Clear live spectra
            </Button>}
            {!readOnly && <div className="ml-auto flex gap-2">
              {dirty && <Button variant="ghost" onClick={() => setDraft(saved)}><Undo2 className="mr-1 h-4 w-4" />Discard</Button>}
              <Button onClick={save} disabled={!dirty || saving}><Save className="mr-1 h-4 w-4" />{saving ? 'Saving…' : 'Save gate settings'}</Button>
            </div>}
          </div>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-t pt-3 text-sm">
            <FileOutput className="h-4 w-4 text-muted-foreground" aria-hidden="true" />
            <span>
              Save: {SAVE_MODE_LABELS[mode]}.{' '}
              <Link href="/dashboard" className="text-muted-foreground underline underline-offset-2 hover:text-foreground">
                Change beside Start run
              </Link>
            </span>
            {status?.file && (
              <span className="text-muted-foreground" data-reading>
                {status.file.writing ? 'Writing' : 'Last run:'} {status.file.file ?? status.file.files?.[0]},{' '}
                {formatCount(status.file.events)} events, {(status.file.bytes / 1e6).toFixed(1)} MB
              </span>
            )}
            {mode === 'coinc' && status?.start_refused && (
              <span className="basis-full text-xs font-medium text-destructive">
                The next run will not start: {status.start_refused}.
              </span>
            )}
          </div>
        </CardContent>
      </Card>

      {draft.gates.length === 0 && (
        <div className="grid gap-3 sm:grid-cols-2">
          {STARTS.map((st) => (
            <button key={st.kind} type="button" onClick={() => addGate(st.kind)}
                    className="rounded-lg border bg-card p-4 text-left hover:bg-muted/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
              <p className="flex items-center gap-2 font-medium"><Plus className="h-4 w-4" />{st.title}</p>
              <p className="mt-1 text-sm text-muted-foreground">{st.line}</p>
            </button>
          ))}
        </div>
      )}

      {draft.gates.map((gate, i) => {
        const savedGate = saved?.gates.find((g) => g.id === gate.id)
        const unchanged = savedGate && JSON.stringify(savedGate) === JSON.stringify(gate)
        const problems = status?.problems[gate.id] ?? []
        return (
          <Card key={gate.id} className={gate.enabled ? '' : 'opacity-70'}>
            <CardContent className="space-y-3 pt-4">
              <fieldset disabled={readOnly} className="min-w-0">
              <GateEditor gate={gate} boards={boards} domains={domains} problems={unchanged ? problems : []}
                          warnings={unchanged ? status?.warnings?.[gate.id] ?? [] : []}
                          onChange={(g) => setGate(i, g)}
                          onDelete={() => setDraft({ ...draft, gates: draft.gates.filter((_, j) => j !== i) })} />
              </fieldset>
              {unchanged && gate.enabled && gate.channels.length > 0 && (gate.partners.length > 0 || gate.min_partners === 0)
                && problems.length === 0 && !gateStatus(gate.id) && (
                // Nothing collected yet: one line, not a row of empty plots.
                <p className="border-t pt-3 text-sm text-muted-foreground">Fills during a run.</p>
              )}
              {unchanged && gate.enabled && gate.channels.length > 0 && (gate.partners.length > 0 || gate.min_partners === 0)
                && problems.length === 0 && gateStatus(gate.id) && (
                <GateResults key={`${gate.id}-${generation}`} gate={gate} status={gateStatus(gate.id)} boards={boards} canAlign={!readOnly}
                             onAligned={(offsets, revisions) => {
                               // Only the offsets changed on the server: keep any unsaved edits.
                               // The new revision is this page's only if it had the one before.
                               setSaved((c) => c && {
                                 ...c, offsets_ns: { ...c.offsets_ns, ...offsets },
                                 revision: c.revision && c.revision === revisions.before ? revisions.after : c.revision,
                               })
                               setDraft((c) => c && { ...c, offsets_ns: { ...c.offsets_ns, ...offsets } })
                               setGeneration((g) => g + 1)
                             }} />
              )}
              {!unchanged && <p className="text-xs text-muted-foreground">Not saved yet.</p>}
            </CardContent>
          </Card>
        )
      })}

      <Collapsible>
        <Card>
          <CollapsibleTrigger asChild>
            <CardHeader className="cursor-pointer select-none pb-3">
              <CardTitle className="flex items-center gap-2 text-base">
                <ChevronDown className="h-4 w-4" />Timing settings
              </CardTitle>
            </CardHeader>
          </CollapsibleTrigger>
          <CollapsibleContent>
            <CardContent className="space-y-4">
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <Label htmlFor="latency">Wait for slower channels</Label>
                <NumericInput id="latency" value={draft.latency_ms} min={100} step={500} className="h-8 w-28"
                              onValueChange={(v) => v >= 100 && setDraft({ ...draft, latency_ms: Math.round(v) })} />
                <span className="text-muted-foreground">ms of data time. Raise it if hits show up as late.</span>
              </div>
              <div>
                <p className="mb-2 text-sm font-medium">Time offsets</p>
                {offsets.length === 0 ? (
                  <p className="text-sm text-muted-foreground">None. "Align in time" on a gate sets them.</p>
                ) : (
                  <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                    {offsets.map(([k, v]) => {
                      const [b, c] = k.split(':')
                      return (
                        <div key={k} className="flex items-center gap-2 text-sm">
                          <span className="min-w-0 flex-1 truncate">{boardLabel(boards.find((x) => x.id === b), b)} · ch {c}</span>
                          <NumericInput value={v} step={1} className="h-8 w-24"
                                        onValueChange={(n) => setDraft({ ...draft, offsets_ns: { ...draft.offsets_ns, [k]: n } })} />
                          <span className="text-muted-foreground">ns</span>
                          <Button variant="ghost" size="icon" aria-label="Remove offset" onClick={() => {
                            const o = { ...draft.offsets_ns }; delete o[k]; setDraft({ ...draft, offsets_ns: o })
                          }}><X className="h-4 w-4" /></Button>
                        </div>
                      )
                    })}
                  </div>
                )}
              </div>
            </CardContent>
          </CollapsibleContent>
        </Card>
      </Collapsible>

      <Card>
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <CardTitle className="text-base">Time between hits</CardTitle>
              {/* The reading guide is help, one click away (and reachable by
                  keyboard and touch), not a paragraph on the page. */}
              <details className="mt-1 text-sm text-muted-foreground">
                <summary className="cursor-pointer select-none rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">How to read it</summary>
                <p className="mt-1 max-w-prose">
                  A random source gives one smooth bump at 1/rate. A cut on its left is the dead time. A spike at short
                  times is double triggering or ringing. Sharp lines are a pulser or periodic noise.
                </p>
              </details>
            </div>
            <Select value={intervalChannel} onValueChange={setIntervalChannel}>
              <SelectTrigger className="h-8 w-auto"><SelectValue placeholder="Channel" /></SelectTrigger>
              <SelectContent>
                {boards.flatMap((b) => Array.from({ length: Number(b.chan) || 16 }, (_, ch) => (
                  <SelectItem key={`${b.id}:${ch}`} value={`${b.id}:${ch}`}>{boardLabel(b, b.id)} · ch {ch}</SelectItem>
                )))}
              </SelectContent>
            </Select>
          </div>
        </CardHeader>
        <CardContent>
          {intervalChannel && (
            <RootPlot fetch={() => getIntervalHistogram(ivBoard, Number(ivChannel))} deps={[intervalChannel]} logx
                      xTitle="Time between hits (ns)" yTitle={COUNTS} />
          )}
        </CardContent>
      </Card>
    </div>
  )
}
