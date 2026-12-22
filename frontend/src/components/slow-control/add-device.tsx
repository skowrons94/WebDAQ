'use client'

import { useEffect, useRef, useState } from 'react'
import { Search } from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { NumericInput } from '@/components/ui/numeric-input'
import { Progress } from '@/components/ui/progress'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Switch } from '@/components/ui/switch'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { useToast } from '@/components/ui/use-toast'
import {
  addSlowDevice, getSlowDiscovery, getSlowDrivers, getSlowPorts, startSlowDiscovery,
  type SlowDiscovery, type SlowDriver, type SlowPort,
} from '@/lib/api'
import { serverMessage } from '@/lib/logbook'

const BAUDS = [1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200]

/**
 * Adding a gauge or a pump: found by asking every free serial port what
 * answers, or given by hand (driver, port, address). Administrators only.
 */
export function AddDevice({ open, onOpenChange, onAdded }: {
  open: boolean
  onOpenChange: (open: boolean) => void
  onAdded: () => void
}) {
  const { toast } = useToast()
  const [tab, setTab] = useState<'find' | 'hand'>('find')
  const [simulated, setSimulated] = useState(false)
  const [ports, setPorts] = useState<SlowPort[]>([])
  const [drivers, setDrivers] = useState<SlowDriver[]>([])
  const [discovery, setDiscovery] = useState<SlowDiscovery | null>(null)
  const [names, setNames] = useState<Record<string, string>>({})
  const [adding, setAdding] = useState<string | null>(null)
  // Nothing answered on the port: the server's message, and "Add anyway".
  const [unanswered, setUnanswered] = useState<{ key: string; message: string; retry: () => void } | null>(null)
  // By hand.
  const [driver, setDriver] = useState('')
  const [port, setPort] = useState('')
  const [address, setAddress] = useState<number | null>(null)
  const [baud, setBaud] = useState<number | null>(null)
  const [label, setLabel] = useState('')
  const timer = useRef<ReturnType<typeof setInterval> | null>(null)

  useEffect(() => {
    if (!open) return
    // A chassis named in a setup file is loaded from one (Setup, Load), not added here.
    getSlowDrivers().then((d) => setDrivers(Array.isArray(d) ? d.filter((x) => !x.configured) : [])).catch(() => setDrivers([]))
    getSlowDiscovery().then(setDiscovery).catch(() => {})
  }, [open])

  useEffect(() => {
    if (!open) return
    getSlowPorts(simulated).then((p) => setPorts(Array.isArray(p) ? p : [])).catch(() => setPorts([]))
  }, [open, simulated])

  const running = discovery?.state === 'running'
  useEffect(() => {
    if (!open || !running) return
    timer.current = setInterval(() => { getSlowDiscovery().then(setDiscovery).catch(() => {}) }, 1000)
    return () => { if (timer.current) clearInterval(timer.current) }
  }, [open, running])

  const free = ports.filter((p) => !p.in_use_by)
  const chosen = drivers.find((d) => d.key === driver)
  const driverLabel = (key: string) => drivers.find((d) => d.key === key)?.label ?? key

  const find = async () => {
    try {
      setDiscovery(await startSlowDiscovery({ ports: free.map((p) => p.port) }))
    } catch (error) {
      toast({ title: 'Search not started', description: serverMessage(error, 'The server did not answer.'), variant: 'destructive' })
    }
  }

  const add = async (key: string, body: Parameters<typeof addSlowDevice>[0], then?: () => void): Promise<boolean> => {
    setAdding(key)
    setUnanswered(null)
    try {
      const device = await addSlowDevice(body)
      toast({ title: `${device.label} added` })
      onAdded()
      then?.()
      return true
    } catch (error) {
      const code = (error as { response?: { data?: { code?: string } } })?.response?.data?.code
      if (code === 'no_answer' && !body.force) {
        setUnanswered({ key, message: serverMessage(error, 'Nothing answered.'),
                        retry: () => { void add(key, { ...body, force: true }, then) } })
      } else {
        toast({ title: 'Not added', description: serverMessage(error, 'The server did not answer.'), variant: 'destructive' })
      }
      return false
    } finally {
      setAdding(null)
    }
  }

  const noAnswer = (key: string) => unanswered?.key === key && (
    <div className="flex flex-wrap items-center gap-2 rounded-md border border-warning/50 bg-warning/5 p-2 text-xs" role="alert">
      <span className="min-w-0 flex-1">{unanswered.message}</span>
      <Button size="sm" variant="outline" className="h-8" onClick={unanswered.retry}>Add anyway</Button>
    </div>
  )

  const addFound = async (f: SlowDiscovery['found'][number]) => {
    const key = `${f.port}|${f.driver}|${f.address ?? ''}`
    const name = (names[key] ?? '').trim() || f.model || driverLabel(f.driver)
    await add(key, { label: name, driver: f.driver, port: f.port, address: f.address ?? undefined }, () => {
      setDiscovery((d) => d && { ...d, found: d.found.filter((x) => x !== f) })
      setPorts((p) => p.map((x) => (x.port === f.port ? { ...x, in_use_by: name } : x)))
    })
  }

  const addByHand = async () => {
    const serial = baud ? { baudrate: baud } : undefined
    await add('hand', { label: label.trim(), driver, port, address: address ?? undefined, serial }, () => {
      setLabel(''); setPort('')
      onOpenChange(false)
    })
  }

  const percent = discovery?.total ? Math.round(100 * (discovery.tried ?? 0) / discovery.total) : 0
  // What was found and is not added yet: a port taken since (added here or
  // elsewhere) drops out, also from an earlier search shown again.
  const taken = new Set(ports.filter((p) => p.in_use_by).map((p) => p.port))
  // (A device with an address shares its line: another address on a port in
  // use stays offered; the one added is removed from the list when added.)
  const found = (discovery?.found ?? []).filter((f) => f.address != null || !taken.has(f.port))
  const foundMessage = discovery?.state === 'done'
    ? (found.length ? `Found ${found.length} device${found.length === 1 ? '' : 's'}.`
       : discovery.found?.length ? 'Everything found is added.' : discovery.message)
    : discovery?.message

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>Add a device</DialogTitle>
          <DialogDescription>Gauges and pumps on serial ports.</DialogDescription>
        </DialogHeader>
        <label className="flex items-center gap-2 text-sm">
          <Switch checked={simulated} onCheckedChange={setSimulated} />
          Simulated devices
        </label>
        <Tabs value={tab} onValueChange={(v) => setTab(v as 'find' | 'hand')}>
          <TabsList className="w-full">
            <TabsTrigger value="find" className="flex-1">Find</TabsTrigger>
            <TabsTrigger value="hand" className="flex-1">By hand</TabsTrigger>
          </TabsList>

          <TabsContent value="find" className="grid gap-3">
            <p className="text-sm text-muted-foreground">
              {free.length ? `${free.length} free port${free.length === 1 ? '' : 's'}.` : 'No free serial port.'}
            </p>
            <Button onClick={() => void find()} disabled={running || !free.length} className="justify-self-start">
              <Search className="mr-1.5 h-4 w-4" />
              {running ? 'Searching…' : 'Find devices'}
            </Button>
            {running && (
              <div className="grid gap-1">
                <Progress value={percent} />
                <p className="text-xs text-muted-foreground">{discovery?.message}</p>
              </div>
            )}
            {!running && foundMessage && discovery?.state !== 'idle' && (
              <p className={discovery?.state === 'failed' ? 'text-sm text-destructive' : 'text-sm text-muted-foreground'}>
                {foundMessage}
              </p>
            )}
            {found.length ? (
              <ul className="grid gap-2">
                {found.map((f) => {
                  const key = `${f.port}|${f.driver}|${f.address ?? ''}`
                  return (
                    <li key={key} className="grid gap-2 rounded-md border p-2">
                      <p className="text-sm">
                        <span className="font-medium">{f.model || driverLabel(f.driver)}</span>
                        <span className="text-muted-foreground"> · {f.port}{f.address != null ? ` · address ${f.address}` : ''}</span>
                      </p>
                      <div className="flex gap-2">
                        <Input aria-label="Name" placeholder={f.model || driverLabel(f.driver)} value={names[key] ?? ''}
                               maxLength={60} onChange={(e) => setNames((n) => ({ ...n, [key]: e.target.value }))} />
                        <Button size="sm" className="h-9" disabled={adding === key} onClick={() => void addFound(f)}>Add</Button>
                      </div>
                      {noAnswer(key)}
                    </li>
                  )
                })}
              </ul>
            ) : null}
          </TabsContent>

          <TabsContent value="hand" className="grid gap-3">
            <div className="grid gap-1.5">
              <Label htmlFor="sc-driver">Device</Label>
              <Select value={driver} onValueChange={(v) => { setDriver(v); setAddress(null); setBaud(null) }}>
                <SelectTrigger id="sc-driver"><SelectValue placeholder="Choose" /></SelectTrigger>
                <SelectContent>
                  {drivers.map((d) => <SelectItem key={d.key} value={d.key}>{d.label}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="sc-port">Port</Label>
              <Select value={port} onValueChange={setPort}>
                <SelectTrigger id="sc-port"><SelectValue placeholder={ports.length ? 'Choose' : 'No serial port'} /></SelectTrigger>
                <SelectContent>
                  {ports.map((p) => {
                    // An addressed device (RS-485) can join another's line;
                    // a current monitor's port is never shared.
                    const shared = !!p.in_use_by && !!chosen?.address && p.in_use_by !== 'a current monitor'
                    const off = !!p.in_use_by && !shared
                    return (
                      <SelectItem key={p.port} value={p.port} disabled={off}
                                  className={off ? 'text-muted-foreground' : undefined}>
                        {p.port}{p.description ? ` · ${p.description}` : ''}
                        {p.in_use_by ? (shared ? ` (used by ${p.in_use_by}: another address)` : ` (used by ${p.in_use_by})`) : ''}
                      </SelectItem>
                    )
                  })}
                </SelectContent>
              </Select>
            </div>
            <div className="flex flex-wrap gap-3">
              {chosen?.address && (
                <div className="grid gap-1.5">
                  <Label htmlFor="sc-address">Address</Label>
                  <NumericInput id="sc-address" className="w-24" min={chosen.address.min} max={chosen.address.max}
                                value={address ?? ''} onValueChange={(v) => setAddress(v)} placeholder={String(chosen.address.default)} />
                </div>
              )}
              <div className="grid gap-1.5">
                <Label htmlFor="sc-baud">Baud</Label>
                <Select value={baud ? String(baud) : 'default'} onValueChange={(v) => setBaud(v === 'default' ? null : Number(v))}>
                  <SelectTrigger id="sc-baud" className="w-32"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="default">{chosen?.serial_defaults?.baudrate ? `${chosen.serial_defaults.baudrate} (default)` : 'Default'}</SelectItem>
                    {BAUDS.filter((b) => b !== chosen?.serial_defaults?.baudrate).map((b) => <SelectItem key={b} value={String(b)}>{b}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
            </div>
            {chosen?.description && <p className="text-xs text-muted-foreground">{chosen.description}</p>}
            {chosen?.source && <p className="text-xs text-muted-foreground">Protocol: {chosen.source}</p>}
            <div className="grid gap-1.5">
              <Label htmlFor="sc-name">Name</Label>
              <Input id="sc-name" value={label} maxLength={60} placeholder="Chamber gauges" onChange={(e) => setLabel(e.target.value)} />
            </div>
            <Button className="justify-self-start" disabled={!driver || !port || !label.trim() || adding === 'hand'}
                    onClick={() => void addByHand()}>
              Add
            </Button>
            {noAnswer('hand')}
          </TabsContent>
        </Tabs>
      </DialogContent>
    </Dialog>
  )
}
