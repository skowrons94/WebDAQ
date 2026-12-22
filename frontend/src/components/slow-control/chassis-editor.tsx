'use client'

import { useEffect, useRef, useState } from 'react'
import { Plus, Trash2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { NumericInput } from '@/components/ui/numeric-input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Switch } from '@/components/ui/switch'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { useToast } from '@/components/ui/use-toast'
import {
  getSlowConfig, updateSlowDevice,
  type ChassisConfig, type ChassisCurrent, type ChassisInput, type ChassisOutput, type ChassisRtd, type SlowDevice,
} from '@/lib/api'
import { serverMessage } from '@/lib/logbook'
import { channelId, chassisIds } from '@/lib/slow-control'

const NONE = '__none'
const KINDS = ['flow', 'pressure', 'temperature', 'current', 'voltage', 'power', 'speed', 'state']
const RTD_TYPES = ['PT_3851', 'PT_3750', 'PT_3911', 'PT_3916', 'PT_3920', 'PT_3928']

/**
 * A chassis's channels: relays (with their end switches), inputs, 4-20 mA
 * inputs, RTDs and the switches' supply lines. Saved whole; the server
 * checks it (a line used twice, an interlock on a channel removed…) and
 * nothing changes if it refuses.
 */
export function ChassisEditor({ device, open, onOpenChange, onChanged }: {
  device: SlowDevice
  open: boolean
  onOpenChange: (open: boolean) => void
  onChanged: () => void
}) {
  const { toast } = useToast()
  const [config, setConfig] = useState<ChassisConfig | null>(null)
  const [failed, setFailed] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  // Ids of the channels as stored: theirs cannot change (interlocks and the scheme name them).
  const [stored, setStored] = useState<Set<string>>(new Set())

  useEffect(() => {
    if (!open) return
    setConfig(null)
    setFailed(null)
    getSlowConfig(device.id).then((c) => { setConfig(c); setStored(chassisIds(c)) })
      .catch((e) => setFailed(serverMessage(e, 'The setup could not be read.')))
  }, [open, device.id])

  const save = async () => {
    if (!config) return
    setSaving(true)
    try {
      // The rules are not sent: the server keeps its own (one changed meanwhile is not undone).
      const { requires: _r, protect: _p, ...channels } = config
      void _r; void _p
      await updateSlowDevice(device.id, { config: channels as ChassisConfig })
      toast({ title: `${device.label} saved` })
      onOpenChange(false)
      onChanged()
    } catch (error) {
      toast({ title: 'Not saved', description: serverMessage(error, 'The server did not answer.'), variant: 'destructive' })
    } finally {
      setSaving(false)
    }
  }

  const set = <K extends keyof ChassisConfig>(key: K, value: ChassisConfig[K]) => setConfig((c) => (c ? { ...c, [key]: value } : c))
  const edit = <T,>(list: T[], i: number, part: Partial<T>) => list.map((x, j) => (j === i ? { ...x, ...part } : x))

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[92vh] overflow-y-auto overflow-x-hidden sm:max-w-6xl">
        <DialogHeader>
          <DialogTitle>{device.label}: channels</DialogTitle>
          <DialogDescription>Lines by slot, as on the chassis: Mod2/port0/line3, Mod3/ai0.</DialogDescription>
        </DialogHeader>
        {failed && <p className="text-sm text-destructive">{failed}</p>}
        {!config && !failed && <p className="text-sm text-muted-foreground">Loading…</p>}
        {config && (
          <div className="grid gap-4">
            <div className="flex flex-wrap items-end gap-x-6 gap-y-3">
              <Field label="Watchdog (s, 0: off)">
                <NumericInput className="w-28" min={0} max={60} step={1} value={config.watchdog_s ?? 0}
                              onValueChange={(v) => { set('watchdog_s', v); if (!v) set('watchdog_network', false) }} />
              </Field>
              <label className="flex items-center gap-2 pb-2 text-sm">
                <Switch checked={!!config.watchdog_network} disabled={!config.watchdog_s}
                        onCheckedChange={(on) => set('watchdog_network', on)} />
                Also when the network is lost
              </label>
            </div>
            {!!config.watchdog_s && (
              <p className="-mt-2 text-xs text-muted-foreground">
                If WebDAQ stops reading the chassis for {config.watchdog_s} s (a frozen computer, or a network down that long), the
                chassis switches every relay off by itself. &quot;Also when the network is lost&quot; makes a network loss do it at once.
              </p>
            )}
            <Tabs defaultValue="outputs">
              <TabsList className="h-auto flex-wrap justify-start">
                <TabsTrigger value="outputs">Relays ({config.outputs.length})</TabsTrigger>
                <TabsTrigger value="inputs">Inputs ({config.inputs.length})</TabsTrigger>
                <TabsTrigger value="currents">4-20 mA ({config.currents.length})</TabsTrigger>
                <TabsTrigger value="rtds">RTDs ({config.rtds.length})</TabsTrigger>
                <TabsTrigger value="supply">Supply ({config.supply.length})</TabsTrigger>
              </TabsList>

              <TabsContent value="outputs" forceMount className="grid gap-2 data-[state=inactive]:hidden">
                {config.outputs.map((o, i) => (
                  <OutputRow key={i} o={o} inputs={config.inputs} fixed={stored.has(o.id)} taken={chassisIds(config)}
                             onChange={(part) => set('outputs', edit(config.outputs, i, part))}
                             onRemove={() => set('outputs', config.outputs.filter((_, j) => j !== i))} />
                ))}
                <AddButton label="Relay" onClick={() => set('outputs', [...config.outputs, {
                  id: channelId('relay', chassisIds(config)), label: 'Relay', line: '', on: 'On', off: 'Off', invert: false,
                  feedback: null, travel_s: 10, cycle_s: 0, danger: [] }])} />
              </TabsContent>

              <TabsContent value="inputs" forceMount className="grid gap-2 data-[state=inactive]:hidden">
                <p className="text-xs text-muted-foreground">An end switch is an input not shown, named as a relay&apos;s open or closed switch.</p>
                {config.inputs.map((x, i) => (
                  <InputRow key={i} x={x} fixed={stored.has(x.id)} taken={chassisIds(config)}
                            onChange={(part) => setConfig((c) => c && withInput(c, i, part))}
                            onRemove={() => setConfig((c) => c && withInput(c, i, null))} />
                ))}
                <AddButton label="Input" onClick={() => set('inputs', [...config.inputs, {
                  id: channelId('input', chassisIds(config)), label: 'Input', line: '', on: 'On', off: 'Off', invert: false, show: true }])} />
              </TabsContent>

              <TabsContent value="currents" forceMount className="grid gap-2 data-[state=inactive]:hidden">
                {config.currents.map((c, i) => (
                  <CurrentRow key={i} c={c} fixed={stored.has(c.id)} taken={chassisIds(config)} onChange={(part) => set('currents', edit(config.currents, i, part))}
                              onRemove={() => set('currents', config.currents.filter((_, j) => j !== i))} />
                ))}
                <AddButton label="4-20 mA input" onClick={() => set('currents', [...config.currents, {
                  id: channelId('current', chassisIds(config)), label: 'Current', channel: '', unit: '', kind: 'flow',
                  scale: [0.004, 0, 0.02, 100], log: false }])} />
              </TabsContent>

              <TabsContent value="rtds" forceMount className="grid gap-2 data-[state=inactive]:hidden">
                {config.rtds.map((r, i) => (
                  <RtdRow key={i} r={r} fixed={stored.has(r.id)} taken={chassisIds(config)} onChange={(part) => set('rtds', edit(config.rtds, i, part))}
                          onRemove={() => set('rtds', config.rtds.filter((_, j) => j !== i))} />
                ))}
                <AddButton label="RTD" onClick={() => set('rtds', [...config.rtds, {
                  id: channelId('temperature', chassisIds(config)), label: 'Temperature', channel: '', rtd_type: 'PT_3851',
                  wires: 4, min_c: -200, max_c: 150 }])} />
              </TabsContent>

              <TabsContent value="supply" forceMount className="grid gap-2 data-[state=inactive]:hidden">
                <p className="text-xs text-muted-foreground">Held high while WebDAQ holds the chassis: the supply of end switches wired between such a line and an input.</p>
                {config.supply.map((line, i) => (
                  <div key={i} className="flex gap-2">
                    <Input aria-label="Supply line" className="max-w-xs font-mono" value={line} placeholder="Mod1/port0/line16"
                           onChange={(e) => set('supply', config.supply.map((x, j) => (j === i ? e.target.value : x)))} />
                    <RemoveButton what={line} onClick={() => set('supply', config.supply.filter((_, j) => j !== i))} />
                  </div>
                ))}
                <AddButton label="Supply line" onClick={() => set('supply', [...config.supply, ''])} />
              </TabsContent>
            </Tabs>
          </div>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>Cancel</Button>
          <Button onClick={() => void save()} disabled={!config || saving}>{saving ? 'Saving…' : 'Save'}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

/** An input changed or removed (null), and the relays that use it as an end switch with it. */
function withInput(c: ChassisConfig, i: number, part: Partial<ChassisInput> | null): ChassisConfig {
  const old = c.inputs[i].id
  const id = part === null ? null : part.id ?? old
  const outputs = id === old ? c.outputs : c.outputs.map((o) => {
    if (!o.feedback) return o
    const fb = { ...o.feedback }
    for (const side of ['on', 'off'] as const) {
      if (fb[side] === old) { if (id) fb[side] = id; else delete fb[side] }
    }
    return { ...o, feedback: fb.on || fb.off ? fb : null }
  })
  const inputs = part === null ? c.inputs.filter((_, j) => j !== i) : c.inputs.map((x, j) => (j === i ? { ...x, ...part } : x))
  return { ...c, inputs, outputs }
}

function AddButton({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <Button variant="outline" size="sm" className="justify-self-start" onClick={onClick}>
      <Plus className="mr-1.5 h-4 w-4" />{label}
    </Button>
  )
}

function RemoveButton({ what, onClick }: { what: string; onClick: () => void }) {
  return (
    <Button size="icon" variant="ghost" aria-label={`Remove ${what || 'this'}`} onClick={onClick}>
      <Trash2 className="h-4 w-4" />
    </Button>
  )
}

/** A field with its name above it. */
function Field({ label, children, className }: { label: string; children: React.ReactNode; className?: string }) {
  return (
    <div className={`grid gap-1 ${className ?? ''}`}>
      <Label className="text-xs text-muted-foreground">{label}</Label>
      {children}
    </div>
  )
}

/** Name and id: the id of a stored channel is fixed (interlocks and the scheme name it). */
function Name({ label, id, fixed, taken, onChange }: {
  label: string; id: string; fixed: boolean; taken: Set<string>; onChange: (part: { label?: string; id?: string }) => void
}) {
  return (
    <Field label={fixed ? `Name (${id})` : 'Name'}>
      <Input value={label} maxLength={60} onChange={(e) => onChange({ label: e.target.value })}
             onBlur={() => {
               if (fixed || !label.trim()) return
               const others = new Set(Array.from(taken).filter((x) => x !== id))
               onChange({ id: channelId(label, others) })
             }} />
    </Field>
  )
}

function Line({ value, onChange, analog }: { value: string; onChange: (v: string) => void; analog?: boolean }) {
  return (
    <Field label={analog ? 'Channel' : 'Line'}>
      <Input className="font-mono" value={value} placeholder={analog ? 'Mod3/ai0' : 'Mod2/port0/line0'} onChange={(e) => onChange(e.target.value)} />
    </Field>
  )
}

function OutputRow({ o, inputs, fixed, taken, onChange, onRemove }: {
  o: ChassisOutput; inputs: ChassisInput[]; fixed: boolean; taken: Set<string>; onChange: (part: Partial<ChassisOutput>) => void; onRemove: () => void
}) {
  const switches = inputs.filter((x) => !x.show)
  const fb = o.feedback ?? {}
  const setFb = (side: 'on' | 'off', v: string) => {
    const next = { ...fb, [side]: v === NONE ? undefined : v }
    if (!next.on) delete next.on
    if (!next.off) delete next.off
    // With an end switch it is told by its switches, no more by its relay.
    onChange(next.on || next.off ? { feedback: next, by_relay: false } : { feedback: null })
  }
  const toggleDanger = (d: 'on' | 'off' | 'cycle', on: boolean) =>
    onChange({ danger: on ? Array.from(new Set([...o.danger, d])) : o.danger.filter((x) => x !== d) })
  return (
    <div className="grid gap-2 rounded-md border p-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
      <Name label={o.label} id={o.id} fixed={fixed} taken={taken} onChange={onChange} />
      <Line value={o.line} onChange={(line) => onChange({ line })} />
      <Field label="On button"><Input value={o.on} maxLength={20} onChange={(e) => onChange({ on: e.target.value })} /></Field>
      <Field label="Off button"><Input value={o.off} maxLength={20} onChange={(e) => onChange({ off: e.target.value })} /></Field>
      <Field label="Open switch">
        <Select value={fb.on ?? NONE} onValueChange={(v) => setFb('on', v)}>
          <SelectTrigger aria-label={`Open switch of ${o.label}`}><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value={NONE}>None</SelectItem>
            {switches.map((x) => <SelectItem key={x.id} value={x.id}>{x.label}</SelectItem>)}
          </SelectContent>
        </Select>
      </Field>
      <Field label="Closed switch">
        <Select value={fb.off ?? NONE} onValueChange={(v) => setFb('off', v)}>
          <SelectTrigger aria-label={`Closed switch of ${o.label}`}><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value={NONE}>None</SelectItem>
            {switches.map((x) => <SelectItem key={x.id} value={x.id}>{x.label}</SelectItem>)}
          </SelectContent>
        </Select>
      </Field>
      <Field label="Travel (s)">
        <NumericInput min={0} max={600} step={1} value={o.travel_s} onValueChange={(travel_s) => onChange({ travel_s })} />
      </Field>
      <Field label="Power cycle (s, 0: none)">
        <NumericInput min={0} max={10} step={0.5} value={o.cycle_s} onValueChange={(cycle_s) => onChange({ cycle_s })} />
      </Field>
      <div className="flex flex-wrap items-end gap-x-4 gap-y-2 pb-2 text-sm sm:col-span-2 lg:col-span-2 xl:col-span-3">
        <label className="flex items-center gap-2"><Switch checked={o.invert} onCheckedChange={(invert) => onChange({ invert })} />Inverted</label>
        {!o.feedback && (
          <label className="flex items-center gap-2" title="No end switches: rules take the relay as the valve.">
            <Switch checked={!!o.by_relay} onCheckedChange={(by_relay) => onChange({ by_relay })} />Told by its relay
          </label>
        )}
        <span className="text-xs text-muted-foreground">Name typed for:</span>
        {(['on', 'off', 'cycle'] as const).map((d) => (
          <label key={d} className="flex items-center gap-1.5">
            <Checkbox checked={o.danger.includes(d)} onCheckedChange={(v) => toggleDanger(d, v === true)} />
            {d === 'on' ? o.on : d === 'off' ? o.off : 'cycle'}
          </label>
        ))}
      </div>
      <div className="flex items-end justify-end"><RemoveButton what={o.label} onClick={onRemove} /></div>
    </div>
  )
}

function InputRow({ x, fixed, taken, onChange, onRemove }: { x: ChassisInput; fixed: boolean; taken: Set<string>; onChange: (part: Partial<ChassisInput>) => void; onRemove: () => void }) {
  return (
    <div className="grid gap-2 rounded-md border p-3 sm:grid-cols-2 lg:grid-cols-[repeat(4,minmax(0,1fr))_auto_auto_auto] lg:items-end">
      <Name label={x.label} id={x.id} fixed={fixed} taken={taken} onChange={onChange} />
      <Line value={x.line} onChange={(line) => onChange({ line })} />
      <Field label="When on"><Input value={x.on} maxLength={20} onChange={(e) => onChange({ on: e.target.value })} /></Field>
      <Field label="When off"><Input value={x.off} maxLength={20} onChange={(e) => onChange({ off: e.target.value })} /></Field>
      <label className="flex items-center gap-2 pb-2 text-sm"><Switch checked={x.invert} onCheckedChange={(invert) => onChange({ invert })} />Inverted</label>
      <label className="flex items-center gap-2 pb-2 text-sm"><Switch checked={x.show} onCheckedChange={(show) => onChange({ show })} />Shown</label>
      <RemoveButton what={x.label} onClick={onRemove} />
    </div>
  )
}

function CurrentRow({ c, fixed, taken, onChange, onRemove }: { c: ChassisCurrent; fixed: boolean; taken: Set<string>; onChange: (part: Partial<ChassisCurrent>) => void; onRemove: () => void }) {
  // Unscaled and scaled again: the scale and unit it had come back.
  const kept = useRef<{ scale: ChassisCurrent['scale']; unit: string }>({ scale: c.scale, unit: c.unit })
  const scale = c.scale ?? kept.current.scale ?? [0.004, 0, 0.02, 100]
  const setScale = (k: number, v: number) => onChange({ scale: scale.map((x, j) => (j === k ? v : x)) as ChassisCurrent['scale'] })
  return (
    <div className="grid gap-2 rounded-md border p-3 sm:grid-cols-2 lg:grid-cols-[repeat(4,minmax(0,1fr))_auto] lg:items-end">
      <Name label={c.label} id={c.id} fixed={fixed} taken={taken} onChange={onChange} />
      <Line analog value={c.channel} onChange={(channel) => onChange({ channel })} />
      <Field label="Unit"><Input value={c.unit} maxLength={12} placeholder="l/min" onChange={(e) => onChange({ unit: e.target.value })} /></Field>
      <Field label="Kind">
        <Select value={c.kind} onValueChange={(kind) => onChange({ kind })}>
          <SelectTrigger aria-label={`Kind of ${c.label}`}><SelectValue /></SelectTrigger>
          <SelectContent>{KINDS.map((k) => <SelectItem key={k} value={k}>{k}</SelectItem>)}</SelectContent>
        </Select>
      </Field>
      <RemoveButton what={c.label} onClick={onRemove} />
      <label className="flex items-center gap-2 pb-2 text-sm md:col-span-1">
        <Switch checked={!!c.scale} onCheckedChange={(on) => {
          if (!on) kept.current = { scale: c.scale, unit: c.unit }
          onChange(on ? { scale, unit: kept.current.unit === 'mA' ? '' : kept.current.unit } : { scale: null, unit: 'mA' })
        }} />Scaled
      </label>
      {c.scale && (
        <>
          <Field label={`At ${+(scale[0] * 1000).toFixed(3)} mA`}>
            <NumericInput value={scale[1]} step="any" aria-label={`Value of ${c.label} at the low current`} onValueChange={(v) => setScale(1, v)} />
          </Field>
          <Field label={`At ${+(scale[2] * 1000).toFixed(3)} mA`}>
            <NumericInput value={scale[3]} step="any" aria-label={`Value of ${c.label} at the high current`} onValueChange={(v) => setScale(3, v)} />
          </Field>
          <label className="flex items-center gap-2 pb-2 text-sm"><Switch checked={c.log} onCheckedChange={(log) => onChange({ log })} />Decades (log)</label>
        </>
      )}
    </div>
  )
}

function RtdRow({ r, fixed, taken, onChange, onRemove }: { r: ChassisRtd; fixed: boolean; taken: Set<string>; onChange: (part: Partial<ChassisRtd>) => void; onRemove: () => void }) {
  return (
    <div className="grid gap-2 rounded-md border p-3 sm:grid-cols-2 lg:grid-cols-[repeat(6,minmax(0,1fr))_auto] lg:items-end">
      <Name label={r.label} id={r.id} fixed={fixed} taken={taken} onChange={onChange} />
      <Line analog value={r.channel} onChange={(channel) => onChange({ channel })} />
      <Field label="Type">
        <Select value={r.rtd_type} onValueChange={(rtd_type) => onChange({ rtd_type })}>
          <SelectTrigger aria-label={`Type of ${r.label}`}><SelectValue /></SelectTrigger>
          <SelectContent>{RTD_TYPES.map((t) => <SelectItem key={t} value={t}>{t.replace('PT_', 'Pt ')}</SelectItem>)}</SelectContent>
        </Select>
      </Field>
      <Field label="Wires">
        <Select value={String(r.wires)} onValueChange={(v) => onChange({ wires: Number(v) })}>
          <SelectTrigger aria-label={`Wires of ${r.label}`}><SelectValue /></SelectTrigger>
          <SelectContent>{[2, 3, 4].map((w) => <SelectItem key={w} value={String(w)}>{w}</SelectItem>)}</SelectContent>
        </Select>
      </Field>
      <Field label="Min °C"><NumericInput min={-273} max={1000} step={1} value={r.min_c} onValueChange={(min_c) => onChange({ min_c })} /></Field>
      <Field label="Max °C"><NumericInput min={-273} max={1000} step={1} value={r.max_c} onValueChange={(max_c) => onChange({ max_c })} /></Field>
      <RemoveButton what={r.label} onClick={onRemove} />
    </div>
  )
}
